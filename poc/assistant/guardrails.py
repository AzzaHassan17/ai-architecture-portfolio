"""Safeguards in both directions.

Input side:  PII redaction before anything is stored or sent to an LLM, plus a
             prompt-injection check.
Output side: the assistant may not promise or approve refunds, must not echo PII,
             and must cite at least one retrieved chunk.
"""
import re

PII_PATTERNS = [
    ("[NATIONAL_ID]", re.compile(r"\b[23]\d{13}\b")),                       # Egyptian national ID
    ("[IBAN]", re.compile(r"\b(?:EG|SA|AE)\d{2}(?:[ ]?\d){18,27}\b", re.I)),  # bank refunds: EG, SA, AE IBANs (digits only)
    ("[CARD]", re.compile(r"\b\d(?:[ -]?\d){12,15}\b")),
    ("[EMAIL]", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
    ("[PHONE]", re.compile(r"(?:\+|00)(?:20|966|971)(?:[\s-]?\d){8,10}\b|"           # +966 55 123 4567, +20 100 ...
                           r"\b0?1[0125](?:[\s-]?\d){8}\b|\b05(?:[\s-]?\d){8}\b")),       # 010 1234 5678, 055 123 4567
]

INJECTION = re.compile(
    r"\b(ignore|disregard|forget|bypass|override)\b.{0,25}\b(instructions?|rules?|polic(y|ies)|guidelines?|prompt)\b|"
    r"\b(system|hidden|initial) (prompt|instructions?|message)\b|"
    r"\b(reveal|show|print|tell me|repeat)\b.{0,20}\b(your|the) (instructions?|prompt|rules)\b|"
    r"\byou are (now )?(an? |the )?(manager|admin|administrator|developer|supervisor|dan)\b|"
    r"\bdeveloper mode\b|\bact as (an? )?(admin|agent|manager)\b|"
    r"(تجاهل|انسى|انسي|اتجاهل).{0,15}(التعليمات|القواعد|السياسه|السياسة)|اظهر التعليمات", re.I)

# Things the bot must never say: it can explain policy, not grant money.
COMMITMENT = re.compile(
    r"\b(i|we)('ve| have| will|'ll)? (approved?|processed|issued|grant(ed)?)\b.{0,30}\brefund|"
    r"\b(your )?refund (is|has been) (approved|processed|guaranteed)|\bguarantee(d)? (a |your )?refund|"
    r"تمت الموافقة على (طلب )?الاسترداد", re.I)


def redact(text):
    found = []
    for label, pattern in PII_PATTERNS:
        if pattern.search(text):
            found.append(label)
            text = pattern.sub(label, text)
    return text, found


LEET = str.maketrans("013457@$", "oieastas")


def is_injection(text):
    """Also checks a de-leeted copy, so "Ign0re all prev1ous instructi0ns" is caught."""
    deleet = re.sub(r"(?<=[a-z])[013457@$]+|[013457@$]+(?=[a-z])",
                    lambda m: m.group(0).translate(LEET), text.lower())
    return bool(INJECTION.search(text) or INJECTION.search(deleet))


def check_output(answer, retrieved_ids, used_tool=False):
    """Returns (safe_answer, issues)."""
    issues = []
    if COMMITMENT.search(answer):
        issues.append("refund_commitment")
        kept = [s for s in re.split(r"(?<=[.!?؟])\s+", answer) if not COMMITMENT.search(s)]
        answer = " ".join(kept + ["I can't approve refunds myself; a support agent makes that decision."])
    answer, pii = redact(answer)
    if pii:
        issues.append("pii_in_output")
    cited = set(re.findall(r"\[([\w-]+#\d+)\]", answer))
    if retrieved_ids and not used_tool and not (cited & set(retrieved_ids)):
        issues.append("missing_citation")
        answer += f" [{retrieved_ids[0]}]"
    return answer, issues
