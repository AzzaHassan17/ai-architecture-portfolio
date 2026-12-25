"""Intent router: runs right after the input guard, before any retrieval.

Chit-chat (greetings, thanks, goodbyes) gets a short reply with no RAG and no
LLM call, and "let me talk to a person" goes straight to a human. Everything
else falls through to tools / RAG. A message only counts as chit-chat when
nothing else is in it, so "hi, can I return a shirt?" is still a policy question.

Rules are enough for the PoC (English, Arabic, Egyptian Arabic). In production
this is a small classifier (~15 ms on CPU) with the same labels.
"""
import re

from .retrieval import normalize

CHIT_CHAT = {
    "greeting": r"hi|hello|hey|good (morning|evening)|how are you|السلام عليكم|سلام|اهلا|مرحبا|ازيك|إزيك|صباح الخير|مساء الخير",
    "thanks": r"thanks?( you)?|thank u|thx|great|perfect|شكرا|متشكر|متشكره|تسلم|ميرسي",
    "bye": r"bye|goodbye|see you|مع السلامه|باي|سلام عليكم",
    "ack": r"ok|okay|alright|got it|sure|cool|تمام|ماشي|اوكي|اوك|حاضر",
}
FILLER = r"[\s,.!?؟،]*(so much|a lot|very much|again|ok(ay)?|كتير|جدا|اوي|يا|حضرتك)?[\s,.!?؟،]*"
# "agent" alone is not enough ("can the delivery agent pick it up?"); it must be a support/human agent.
HANDOFF = re.compile(
    r"\b(human|real person|live (agent|chat)|representative|support agent|"
    r"(talk|speak|chat|connect|transfer|put) (me )?(to|with|through to) (an? |the |your )?"
    r"(agent|person|someone|somebody|human|manager|supervisor|customer (service|support)|support( team)?))\b|"
    r"(اكلم|أكلم|كلمني|حولني|حوّلني|وصلني|عايز|عاوز|محتاج).{0,15}(\bحد\b|موظف|مدير|المدير|مشرف|خدمه العملاء|خدمة العملاء)", re.I)

REPLIES = {
    "greeting": {"en": "Hi! I can help with returns, refunds, shipping, warranty or one of your orders. What do you need?",
                 "ar": "أهلاً بيك! أقدر أساعدك في الإرجاع والاسترداد والشحن والضمان أو في أي طلب من طلباتك. محتاج إيه؟"},
    "thanks": {"en": "You're welcome! Anything else about your order or our policies?",
               "ar": "العفو! محتاج أي حاجة تانية بخصوص طلبك أو سياساتنا؟"},
    "bye": {"en": "Thanks for chatting with Rawaj. Have a good day!",
            "ar": "شكراً إنك كلمت رواج. يومك سعيد!"},
    "ack": {"en": "Alright. Is there anything else I can help you with?",
            "ar": "تمام. محتاج أي حاجة تانية؟"},
    "handoff": {"en": "Sure, I'm connecting you to a support agent now. They'll see this conversation, so you won't need to repeat yourself.",
                "ar": "حاضر، هحوّلك دلوقتي لموظف خدمة العملاء، وهيشوف المحادثة دي فمش هتحتاج تعيد كلامك."},
}


ANY_CHIT_CHAT = "|".join(CHIT_CHAT.values())
ONLY_CHIT_CHAT = re.compile(rf"{FILLER}({ANY_CHIT_CHAT}){FILLER}(({ANY_CHIT_CHAT}){FILLER})*", re.I)
FIRST_WORD = {label: re.compile(rf"{FILLER}({p})\b", re.I) for label, p in CHIT_CHAT.items()}


def classify(text):
    """Returns one of: greeting, thanks, bye, handoff, task."""
    t = normalize(text).strip()
    if HANDOFF.search(t):
        return "handoff"
    if ONLY_CHIT_CHAT.fullmatch(t):       # "hi thanks" counts too; label it by its first word
        return next((label for label, p in FIRST_WORD.items() if p.match(t)), "greeting")
    return "task"


def reply(intent, lang):
    return REPLIES[intent][lang]
