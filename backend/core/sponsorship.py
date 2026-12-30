"""What a posting says about visa sponsorship.

detect_sponsorship() reads a description sentence by sentence and gives the one
value stored in jobs.sponsorship, which the scorer, the alerts and the dashboard
all use:

    -1  the posting says sponsorship is not provided
     1  the posting says it is offered
     0  it says nothing, or the answer is unclear

Only a plain refusal is -1. A question, a hedge ("may not be able to"), a
condition, "not for every role", support for visa transfers, and sponsorship of
something else (events, tuition, an export licence, a security clearance) are
not. Citizenship, US person and clearance requirements are not part of the rule.

A posting with both a refusal and an offer is 0, unless a refusal names this
role, position or programme.
"""
import re
from collections.abc import Iterator

NOT_PROVIDED = -1
UNCLEAR = 0
OFFERED = 1

# --- splitting into sentences ------------------------------------------------

# The words every sentence that matters holds at least one of.
_TOPIC = ("sponsor", "visa", "transfer", "h1b", "h-1b")
_ABBREVIATIONS = re.compile(r"\b(u\.s\.a|u\.s|u\.k|e\.g|i\.e|etc)\.", re.I)
# "... in the U.S. If you ...": this period also ends the sentence.
_CLOSING_ABBREVIATION = re.compile(
    r"\b((?i:u\.s\.a|u\.s|u\.k|etc))\.(?=\s+(?:We|If|This|Please|The|Our|You|At|Unfortunately)\b)")
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\|")
# A bullet, dash or pictogram in front of a list item.
_MARKER = re.compile(r"[^\w\s(\"'$]{1,3}\s*")
# A label or a question about sponsorship whose answer follows on its own.
_LABEL = re.compile(r"(?:visa |immigration |h-?1b )?sponsorship"
                    r"(?: available| offered| provided)?\s*[:?]?$")
_ANSWER = re.compile(r"(?:no|none|not available|not provided|not offered|not at this time|"
                     r"yes|available)[.!]*")


def _awaits_answer(sentence: str) -> bool:
    if sentence.endswith("?"):
        return "sponsorship" in sentence and not re.search(r"\byou\b", sentence)
    return len(sentence.split()) <= 6 and _LABEL.search(sentence) is not None


def _sentences(text: str) -> Iterator[tuple[bool, str]]:
    """(is a list item, sentence) pairs, lower-cased. "Label" and "No" are joined."""
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\xa0", " ")
    text = _CLOSING_ABBREVIATION.sub(lambda m: m.group(1).replace(".", "") + " .", text)
    text = _ABBREVIATIONS.sub(lambda m: m.group(1).replace(".", ""), text).lower()
    parts = []
    for line in text.split("\n"):
        # A long line about something else is not split, only kept as a gap so
        # that a label cannot take an answer from further down.
        if len(line) > 30 and not any(word in line for word in _TOPIC):
            parts.append((False, ""))
            continue
        for piece in _SENTENCE_END.split(line):
            piece = " ".join(piece.split())
            marker = _MARKER.match(piece)
            body = piece[marker.end():] if marker else piece
            if body:
                parts.append((marker is not None, body))
    i = 0
    while i < len(parts):
        listed, sentence = parts[i]
        if (i + 1 < len(parts) and _awaits_answer(sentence)
                and _ANSWER.fullmatch(parts[i + 1][1])):
            sentence = f"{sentence.rstrip(' :?')}: {parts[i + 1][1]}"
            i += 1
        yield listed, sentence
        i += 1


# --- what a sentence is about ------------------------------------------------

_VISA_WORDS = re.compile(r"\bvisas?\b|immigration|work permit|work authori[sz]ation|h-?1b")
# Sponsorship of something that is not a visa.
_OTHER_SPONSORSHIP = re.compile(
    r"export (?:licen|control|law)|clearance|"
    r"\b(?:event|conference|meetup|hackathon|tuition|education|educational|mba|degree|study|"
    r"certification|training|sports?|team|club|league|community|brand|marketing|title|booth|"
    r"vendor|executive|stakeholder|leadership|formal|bin|charity) sponsor|"
    r"\bsponsorship from (?:[\w-]+ )?(?:leadership|leaders|executives?|management|stakeholders)\b|"
    r"\bsponsor(?:s|ing)? (?:[\w-]+ ){0,3}?(?:events?\b|conferences?\b|meetups?\b|"
    r"hackathons?\b|clubs?\b|charit|tuition\b)|"
    r"\bsponsorships? (?:of|for) (?:[\w-]+ ){0,2}?"
    r"(?:events?|conferences?|meetups?|hackathons?|clubs?|charit\w*|galas?)\b|"
    r"\bsponsorship\b[^.!?]{0,40}\b(?:for|of) (?:this|the) (?:event|conference|meetup|hackathon)\b")


def _about_something_else(sentence: str) -> bool:
    return bool(_OTHER_SPONSORSHIP.search(sentence)) and not _VISA_WORDS.search(sentence)


# --- refusals ----------------------------------------------------------------

# Words allowed between a verb or "no" and the word "sponsorship" or "visa".
_Q = (r"(?:(?:any|a|an|the|new|either|or|and|nor|current|future|additional|type|kind|form|"
      r"visa|visas|immigration|employment|employer|company|work|permit|h-?1b|h1-b|status|"
      r"based|of|for|support|assistance|relocation|tuition|in|related|related to)[ ,/()-]+)")
_NEG = (r"(?:unable to|not able to|not in a position to|cannot|can't|can not|will not|won't|"
        r"would not|do not|don't|does not|doesn't|are not|aren't|is not|isn't|we're not|not)")
_FILL = (r"(?:(?:currently|presently|at this time|be able to|be|able to|yet|to|also|"
         r"have the (?:ability|capacity) to|arrange or) )*")
# "sponsorship" used about something else, or a phrase that removes a limit.
_NOT_VISA = (r"(?![ -]*(?:restriction|limit|fee|cost|strateg|program|activation|package|tier|"
             r"deliverable|sales|budget|portfolio|evaluation|responsib|model|bank|experience|"
             r"event|deal|agreement|revenue|proposal))")
_NEEDS = r"\b(?:require|requires|requiring|need|needs|needing)\b"
_TAKE_ON = r"(?:consider|accept|hire|employ|proceed with)"
# "visa sponsorship program" is about visas, unlike other sponsorship programmes.
_VISA_PROGRAMME = re.compile(
    r"\b((?:visa|immigration|employment|h-?1b) sponsorship) program(?:me)?s?\b")

_REFUSALS = [re.compile(p) for p in (
    # no (visa) sponsorship
    r"\bno " + _Q + r"{0,4}sponsorship\b(?![ -]*requirement)" + _NOT_VISA,
    # without (current or future) sponsorship
    r"\bwithout (?:the )?(?:(?:need|requirement) (?:for|of) |requiring |needing )?"
    + _Q + r"{0,8}sponsorship\b" + _NOT_VISA,
    # will not / unable to sponsor <a visa, a person or nothing more>
    r"\b" + _NEG + " " + _FILL + r"sponsor(?:ing)?\b(?: or (?:take over|transfer))?"
    r"(?= " + _Q + r"{0,4}(?:sponsorship|visas?|work (?:visas?|permits?|authori[sz]ation)|"
    r"employment|immigration|h-?1b|applicants?|candidates?|individuals?|foreign)\b"
    r"| (?:at this time|for this|for the (?:role|position))"
    r"| you(?= for (?:a )?(?:work )?visa| ?[.!,]| ?$)"
    r"| ?[.!,;]| ?$)",
    # does not offer / provide / support (visa) sponsorship
    r"\b" + _NEG + " " + _FILL + r"(?:offer|provide|support|extend|accommodate|assist with|"
    r"facilitate|consider|include|engage in|arrange|help with)(?:ing|s)? " + _Q + r"{0,6}"
    r"(?:(?<!relocation )sponsorship|sponsor (?:a |an )?(?:work |employment )?visas?|"
    r"visa sponsorships?|(?:work|employment) visas?|visa applications?|"
    r"visas(?= ?[.!,;]| ?$| for this| at this time))\b" + _NOT_VISA,
    r"\bsponsorship is not something (?:that )?we (?:can |are able to )?(?:offer|provide)\b",
    r"\bnot (?:a|an) (?:licen[cs]ed )?(?:visa|h-?1b) sponsor\b",
    # "authorization that does not require sponsorship"
    r"\b(?:authori[sz]ation|authori[sz]ed to work|right to work|eligible to work)\b"
    r"[^.!?]{0,60}\bthat (?:does|will|would) not (?:now or in the future )?require\b"
    r"[^.!?]{0,60}\bsponsorship\b",
    r"\b(?:authori[sz]ed|eligible) to work\b[^.!?]{0,80}\bnot (?:requiring|needing)\b"
    r"[^.!?]{0,40}\bsponsorship\b",
    r"\bno visas?(?: (?:sponsorship|support|assistance)\b" + _NOT_VISA
    + r"| and no relocation (?:support|assistance))",
    # not eligible for sponsorship
    r"\b(?:not (?:currently )?eligible|ineligible|not qualify|not qualified) "
    r"(?:for|to receive) " + _Q + r"{0,5}sponsorship\b",
    r"\bnot (?:currently )?eligible to be sponsored\b",
    r"\bnot (?:currently )?(?:(?:visa[ -])?sponsorship|visa)[ -]eligible\b",
    r"\bnot (?:currently )?eligible for (?:a )?(?:work |employment )?visa"
    r"(?=[.!,;]|$| sponsorship)",
    # label form
    r"\bsponsorship(?: available| offered| provided)?\s*[:\u2013\u2014-]\s*"
    r"(?:no\b(?! (?:issue|problem|worr|restriction|limit|cap|need))|none\b|"
    r"not (?:available|offered|provided|at this time))",
    # candidates must not require sponsorship
    r"\b(?:must|required to|should)\b[^.!?]{0,120}\b(?:not|never) "
    r"(?:now or in the future |currently or in the future )?(?:require|need)\b"
    r"[^.!?]{0,60}\bsponsorship\b",
    r"\b(?:applicants?|candidates?|you) (?:cannot|can't) (?:require|need)\b"
    r"[^.!?]{0,60}\bsponsorship\b",
    r"\b(?:not (?:able to )?|unable to |cannot |can't |won't )" + _TAKE_ON + r"\b"
    r"[^.!?]{0,60}" + _NEEDS + r"[^.!?]{0,40}\bsponsorship\b",
    _NEEDS + r"[^.!?]{0,40}\bsponsorship\b[^.!?]{0,60}\b(?:"
    r"(?:cannot|can't|will not|won't) be (?:considered|accepted|hired)|"
    r"(?:will not|won't) be able to " + _TAKE_ON + r"|"
    r"(?:are|is) not eligible(?= for this | to apply|[.!,;]|$))",
    r"\b(?:do not|don't) apply if you (?:currently )?(?:require|need)\b[^.!?]{0,60}"
    r"\bsponsorship\b",
    r"\bonly (?:[\w-]+ ){0,3}?(?:who|that) (?:do not|don't|does not|will not|won't) "
    r"(?:now or in the future )?(?:require|need)\b[^.!?]{0,60}\bsponsorship\b",
)]
# "sponsorship ... is not available"
_UNAVAILABLE = re.compile(
    r"\bsponsorship\b" + _NOT_VISA
    + r"(?:(?!\b(?:but|although|however|while|whereas|available|offered|provided|if|so|"
    r"because)\b)[^.;:!?]){0,80}?(?:"
    r"\b(?:is|are|was|will be|would be|can be|could be|be|will|can) not "
    r"(?:currently |being |be )?(?:available|offered|provided|supported|possible)\b|"
    r"\b(?:cannot|can't|won't|will not) (?:currently )?be "
    r"(?:available|offered|provided|supported)\b|"
    r"\b(?:isn't|aren't) (?:currently |being )?(?:available|offered|provided|supported|possible)\b|"
    r"\b(?:is|are) unavailable\b|"
    r"\bnot (?:currently )?(?:available|offered|provided)\b)")

# What "not every ..." can count, besides candidates.
_PLACES = r"(?:roles?|positions?|locations?|countr(?:y|ies)|offices?|regions?|teams?)"
# Sentences that are not a plain refusal.
_HEDGED = re.compile(
    r"\b(?:may|might) (?:not\b|be unable\b)|"
    r"\bnot (?:always|guaranteed|necessarily|unable|obligated)\b|\bnever (?:been )?unable\b|"
    r"\b(?:generally|typically|usually|normally)\b|\bin (?:most|some|many) cases\b|"
    r"\b(?:every|some|certain|select|most) (?:[\w-]+ )?(?:" + _PLACES + r"|cases?)\b|"
    r"\ball (?:[\w-]+ )?" + _PLACES + r"\b|\bnot all\b|"
    r"\b(?:for|sponsor) (?:every|all|some|certain) (?:[\w-]+ )?(?:candidates?|applicants?)\b|"
    r"case[- ]by[- ]case|\bwith (?:or|and) without\b|\bwhether\b|\bregardless\b|\bpreferred\b|"
    r"\bencouraged? (?:you )?to apply\b|\bunless\b|\bexcept\b|"
    # a condition, other than "if you need sponsorship"
    r"\bif\b(?! (?:you|they|applicants|candidates) (?:will |would |do |currently )?"
    r"(?:require|need))")
# An "if" about who should apply, not about what the employer does.
_WHO_APPLIES = re.compile(r"\b(?:only apply|apply only|(?:do not|don't) apply) if\b")
# Only a green card is ruled out, or some kinds of visa are still taken on.
_GREEN_CARD_ONLY = re.compile(
    r"\b(?:green card|permanent residency) sponsorship\b|"
    r"\bsponsorship (?:for|of) (?:[\w-]+ ){0,2}?(?:green cards?|permanent residency)\b")
_OTHER_VISAS_TAKEN = re.compile(
    r"\bbut (?:[\w-]+ )?(?:can|will|do|are able to) (?:also )?(?:support|sponsor|consider|accept)\w* "
    r"(?:[\w-]+ ){0,3}?(?:tn|e-?3|o-?1|j-?1|l-?1|h-?1b1?)\b|"
    r"\b(?:tn|e-?3|o-?1) (?:and [\w-]+ )?(?:visas? )?(?:are |is )?(?:still )?"
    r"(?:supported|welcome|considered|accepted)\b")


def _refuses(sentence: str) -> bool:
    sentence = _VISA_PROGRAMME.sub(r"\1", sentence)
    if _HEDGED.search(_WHO_APPLIES.sub("", sentence)):
        return False
    if _OTHER_VISAS_TAKEN.search(sentence):
        return False
    if _GREEN_CARD_ONLY.search(sentence) and not re.search(r"\bvisas?\b|h-?1b", sentence):
        return False
    if any(pattern.search(sentence) for pattern in _REFUSALS):
        return True
    # "we provide visa sponsorship and relocation is not provided" is no refusal.
    affirmed = _AFFIRMED.search(sentence)
    return _UNAVAILABLE.search(sentence, affirmed.end() if affirmed else 0) is not None


# The employer helps with some kinds of sponsorship.
_TRANSFERS = re.compile(
    r"\b(?:can|will|do|does|we|also) (?:happily )?(?:support|consider|sponsor|accept|welcome|"
    r"process)s? (?:[\w-]+ ){0,3}?transfers?\b|"
    r"(?<!\bno )(?<!\bno visa )\btransfers? (?:are |is )?"
    r"(?:welcome|supported|considered|accepted|possible|available)\b")


def _supports_transfers(sentence: str) -> bool:
    return (("sponsor" in sentence or _VISA_WORDS.search(sentence) is not None)
            and _TRANSFERS.search(sentence) is not None)


# --- offers ------------------------------------------------------------------

_WILL = r"(?:do |can |will |are able to |are happy to |are open to |also )?"
_AFFIRMED = re.compile(
    r"\bwe " + _WILL + r"(?:offer|provide|sponsor)(?:s|ing)?\b"
    r"(?: and take over sponsorship of)? (?:[\w-]+ ){0,4}?(?:visa sponsorships?|visas?|sponsorship)\b")
_OFFERS = [_AFFIRMED] + [re.compile(p) for p in (
    r"\bwe " + _WILL + r"sponsors? (?:h-?1b|work permits?)\b",
    r"\b(?:sponsorship|visa support)(?: (?:&|and|\+) relocation(?: (?:support|assistance))?)?"
    r" (?:is |are )?(?:also )?(?:available|offered|provided)\b",
    r"\bwe " + _WILL + r"(?:offer|provide)s? (?:[\w-]+ ){0,3}?visa (?:support|assistance)\b",
    r"\bwe will (?:make every reasonable effort to )?(?:get you a visa|"
    r"sponsor (?:your |a |the )?(?:work )?(?:visa|h-?1b|work permit))\b",
    r"\bis eligible for (?:visa |immigration |h-?1b )sponsorship\b",
    r"\bsponsorship(?: available| offered| provided)?\s*[:\u2013\u2014-]\s*(?:yes|available)\b",
)]
# Doubt is looked for from here to the end of the offer.
_NEW_CLAUSE = re.compile(r"\b(?:but|however|although)\b")
# In front of an offer, any of these takes it back or makes it unsure.
_DOUBT = re.compile(
    r"\b(?:no|not|unable|cannot|can't|won't|don't|doesn't|aren't|isn't|without|unless|may|"
    r"might|some|certain|select|limited)\b|"
    r"\b(?:if|whether|when|where) (?:[\w-]+ ){0,2}?sponsorship\b|\bwhether\b")
# A list entry or a short tag that only names the benefit.
_BENEFIT = re.compile(r"(?:visa |immigration |h-?1b )sponsorship"
                      r"(?: (?:&|and|\+) relocation(?: (?:support|assistance))?)?[.!]?")
_H1B_TAG = re.compile(r"\bh-?1b (?:visa )?sponsor(?:ship)?[.!]?$")
_NOT_A_TAG = re.compile(r"\b(?:no|not|experience|knowledge|familiar|manag\w*|coordinat\w*|"
                        r"administ\w*|oversee\w*|with|about)\b")


def _offers(sentence: str) -> bool:
    for pattern in _OFFERS:
        found = pattern.search(sentence)
        if found and not _DOUBT.search(_NEW_CLAUSE.split(sentence[:found.end()])[-1]):
            return True
    return False


def _lists_it(listed: bool, sentence: str) -> bool:
    if listed and _BENEFIT.fullmatch(sentence):
        return True
    return bool(_H1B_TAG.search(sentence)) and not _NOT_A_TAG.search(sentence)


# --- the answer --------------------------------------------------------------

_THIS_ROLE = re.compile(
    r"\bthis (?:specific )?(?:roles?|position|opening|opportunity|job|internship|fellowship|"
    r"programme?)\b|\bthese programmes\b")
# Ruled out for one kind of role or person, such as "for interns".
_ONE_KIND = re.compile(
    r"\bfor (?:(?!this )[\w-]+ )?(fellow|intern|internship|contract|contractor|student|"
    r"temporary|part-time)(?:s\b| (?:roles?|positions?)\b)")
# The words in a title that make the posting one of that kind.
_KIND_TITLES = {
    "fellow": r"fellow(?:s|ship)?", "intern": r"intern(?:s|ship)?",
    "internship": r"intern(?:s|ship)?", "contract": r"contract(?:or)?",
    "contractor": r"contract(?:or)?", "student": r"(?:student|intern(?:s|ship)?)",
    "temporary": r"(?:temporary|temp)", "part-time": r"part[- ]time",
}


def _for_others(sentence: str, title: str) -> bool:
    """True when a refusal covers a kind of role that this posting is not."""
    found = _ONE_KIND.search(sentence)
    if not found or _THIS_ROLE.search(sentence):
        return False
    return re.search(rf"\b{_KIND_TITLES[found.group(1)]}\b", title.lower()) is None


def _names_this_role(sentence: str) -> bool:
    return bool(_THIS_ROLE.search(sentence) or _ONE_KIND.search(sentence))


def detect_sponsorship(text: str | None, title: str | None = "") -> int:
    """NOT_PROVIDED, UNCLEAR or OFFERED for a posting's description.

    `text` is plain text; pass the whole description, not a shortened copy.
    `title` only decides what a refusal "for fellows" or "for interns" covers.
    """
    text = text or ""
    lowered = text.lower()
    if "sponsor" not in lowered and "visa" not in lowered:
        return UNCLEAR
    refusals, offered, listed_as_benefit, transfers = [], False, False, False
    for listed, sentence in _sentences(text):
        transfers = transfers or _supports_transfers(sentence)
        if "sponsor" not in sentence and "visa" not in sentence:
            continue
        if _about_something_else(sentence) or sentence.endswith("?"):
            continue
        if _refuses(sentence):
            if not _for_others(sentence, title or ""):
                refusals.append(sentence)
        elif _offers(sentence):
            offered = True
        elif _lists_it(listed, sentence):
            listed_as_benefit = True
    if not refusals:
        return OFFERED if offered or listed_as_benefit else UNCLEAR
    if transfers or (offered and not any(_names_this_role(s) for s in refusals)):
        return UNCLEAR
    return NOT_PROVIDED
