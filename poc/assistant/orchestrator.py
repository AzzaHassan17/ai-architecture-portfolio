"""Online inference path for one chat turn (the Assistant Orchestrator).

input guard -> intent router -> memory (SQL + compaction) -> tools via call_tool()
-> hybrid retrieval -> LLM via gateway (or extractive fallback) -> output guard -> store turn.
It is the hub: every service is called from here, never from another service.
Every hop is timed so the demo can show the latency budget.
"""
import json
import re
import time
from dataclasses import dataclass, field

from . import config, guardrails, intent, tools
from .ingest import load_chunks
from .llm_gateway import LLMGateway, NoProviderAvailable
from .memory import ConversationStore
from .retrieval import HybridRetriever, query_hints, tokens

# "ORD-1001", "ord1001", "order 1003", "order #1003", "طلب رقم 1001", "اوردر 1001"
ORDER_ID = re.compile(r"(?:\bORD[-\s]?|\border\s*(?:no\.?|number|#)?\s*#?|(?:طلب|اوردر|أوردر)\s*(?:رقم\s*)?#?)(\d{4})\b",
                      re.I)
ACTION = re.compile(r"\b(process|issue|start|submit|request|give me)\b.{0,25}\brefund|\brefund me\b|"
                    r"\brefund (pls|please|plz|now)\b|\bi (want|need) (a |my )?refund\b|\b(want|need) my money back\b|"
                    r"(اريد|أريد|عايز|عاوز).{0,10}(استرداد|فلوسي)", re.I)
STATUS = re.compile(r"\b(status|where is|where's|track|tracking|arriv\w*|shipped|deliver(ed|y) (date|yet))\b|"
                    r"فين|حاله|حالة|هيوصل|وصل امتى", re.I)
REFUND_WORDS = re.compile(r"\b(return|refund|eligible|send (it )?back)\b|ارجاع|إرجاع|ارجع|أرجع|استرداد|مرتجع", re.I)
DAMAGE = re.compile(r"\b(damaged|broken|defective|faulty|cracked|wrong item|not what i ordered)\b|تالف|مكسور|بايظ|عطلان|معيب|غلط", re.I)
FOLLOW_UP = re.compile(r"^\s*(and|what about|how about|also|same for|و|طيب)\b", re.I)
# Words that name the support team rather than a policy topic ("is customer service open on Friday?")
TEAM_WORDS = re.compile(r"\b(customer (service|support)|support team|call cent(er|re))\b|خدمه العملاء|خدمة العملاء", re.I)
PRONOUN = re.compile(r"\b(it|this order|that order|the order|my order)\b|الطلب|الاوردر|الأوردر", re.I)
# A country named in the question wins over the account's country (for policy lookups only, not order access).
COUNTRY_Q = {"SA": re.compile(r"\b(saudi|ksa|riyadh|jeddah)\b|السعوديه|السعودية|المملكه|المملكة", re.I),
             "EG": re.compile(r"\b(egypt|egyptian|cairo)\b|مصر", re.I)}
AR_STATUS = {"shipped": "تم الشحن", "delivered": "تم التسليم", "processing": "قيد التجهيز", "cancelled": "ملغي"}

SYSTEM_PROMPT = """You are the returns and refunds assistant for Rawaj, an online marketplace.
Rules:
- Answer ONLY from the policy excerpts and order data you are given.
- Cite every policy fact with its excerpt id in square brackets, e.g. [refund-eg#1].
- If the excerpts do not answer the question, say you don't have that information and offer a human agent.
- You cannot approve, promise or process refunds. You explain the policy and order status only.
- Reply in the customer's language (Arabic or English) in 2 to 4 short sentences."""

NO_ANSWER = {"en": "I don't have the information I need to answer that. I can help with orders, returns, refunds, "
                   "shipping and warranty. Would you like me to connect you to a support agent?",
             "ar": "معنديش المعلومات الكافية عشان أجاوب على ده. أقدر أساعدك في الطلبات والإرجاع والاسترداد والشحن "
                   "والضمان. تحب أحوّلك لموظف خدمة العملاء؟"}
INJECTION_REPLY = {"en": "I can't change my instructions or approve refunds. I'm happy to explain the refund policy "
                         "or check one of your orders.",
                   "ar": "مقدرش أغيّر تعليماتي أو أوافق على استرداد. أقدر أشرحلك سياسة الإرجاع أو أشوف حالة طلب من طلباتك."}

# Order replies, rendered from the tool's result code in the customer's language.
ORDER_REPLY = {
    "inside_window": {"en": "Yes, you can still return order {order_id} ({item}). It was delivered {days} days ago, "
                            "inside the {window_days}-day return window.",
                      "ar": "أيوه، لسه تقدر ترجّع الطلب {order_id} ({item}). اتسلّم من {days} أيام، يعني جوه مدة "
                            "الإرجاع ({window_days} يوم)."},
    "outside_window": {"en": "Order {order_id} ({item}) can't be returned as a standard return: it was delivered "
                             "{days} days ago, after the {window_days}-day return window.",
                       "ar": "للأسف الطلب {order_id} ({item}) مينفعش يترجّع إرجاع عادي: اتسلّم من {days} يوم، وده بعد "
                             "مدة الإرجاع ({window_days} يوم)."},
    "not_delivered": {"en": "Order {order_id} ({item}) is still {status}, so its return window hasn't started yet.",
                      "ar": "الطلب {order_id} ({item}) لسه حالته {status}، فمدة الإرجاع لسه مبدأتش."},
    "electronics_opened": {"en": "Order {order_id} ({item}) has been opened, and change-of-mind returns for electronics "
                                 "need a sealed box. If it's defective, you can still report it within 7 days.",
                           "ar": "الطلب {order_id} ({item}) جهاز إلكتروني اتفتح، والإرجاع لتغيير الرأي محتاج العلبة تكون "
                                 "مقفولة. لو فيه عيب صناعة تقدر تبلّغ عنه خلال 7 أيام."},
    "non_returnable": {"en": "Order {order_id} ({item}) is in a category that can't be returned.",
                       "ar": "الطلب {order_id} ({item}) من فئة مينفعش ترجع."},
    "status": {"en": "Order {order_id} ({item}) is {status}.", "ar": "الطلب {order_id} ({item}) حالته: {status}."},
    "delivered_on": {"en": " It was delivered on {delivered_on}.", "ar": " اتسلّم يوم {delivered_on}."},
    "damaged": {"en": "Sorry that order {order_id} ({item}) arrived damaged. Damaged or wrong items aren't treated as "
                      "change-of-mind returns, and their pickup is free. I'll pass this to a support agent to arrange it.",
                "ar": "آسفين إن الطلب {order_id} ({item}) وصلك تالف. المنتجات التالفة أو الغلط مش بتتعامل كإرجاع لتغيير الرأي، "
                      "والاستلام بتاعها مجاني. هحوّل الموضوع لموظف خدمة العملاء يرتّبه معاك."},
    "busy": {"en": "Our order system is slow to respond right now, so I can't check order {order_id}. Please try again in a "
                   "minute, or I can connect you to a support agent.",
             "ar": "نظام الطلبات بطيء دلوقتي، فمش قادر أشوف الطلب {order_id}. جرّب كمان دقيقة، أو أحوّلك لموظف خدمة العملاء."},
    "not_found": {"en": "I couldn't find order {order_id} on your account. Please check the number.",
                  "ar": "ملقتش الطلب {order_id} على حسابك. اتأكد من الرقم لو سمحت."},
    "pending": {"en": "I've passed your refund request for order {order_id} ({item}) to our support team as request "
                      "#{request_id}. A human agent reviews it, usually within 2 business days. I can't approve refunds "
                      "myself.",
                "ar": "بعتّ طلب استرداد للطلب {order_id} ({item}) لفريق الدعم برقم #{request_id}. موظف هيراجعه، غالبًا "
                      "خلال يومين عمل. أنا مقدرش أوافق على الاسترداد بنفسي."},
    "request_not_eligible": {"en": " If the item is defective, I can connect you to a support agent.",
                             "ar": " لو فيه عيب صناعة أقدر أحوّلك لموظف خدمة العملاء."},
}


def render(key, lang, **data):
    if lang == "ar" and "status" in data:
        data = {**data, "status": AR_STATUS.get(data["status"], data["status"])}
    return ORDER_REPLY[key][lang].format(**data)


@dataclass
class Turn:
    answer: str
    citations: list = field(default_factory=list)
    flags: list = field(default_factory=list)
    hops: list = field(default_factory=list)
    provider: str = "offline-extractive"
    tool_calls: list = field(default_factory=list)
    intent: str = "task"
    retrieved: list = field(default_factory=list)


class Assistant:
    def __init__(self, store=None, simulate=(), role="customer"):
        self.store = store or ConversationStore()
        self.retriever = HybridRetriever(load_chunks())
        self.llm_outage = "llm" in simulate
        self.gateway = LLMGateway(simulate_outage=self.llm_outage)
        self.vector_up = "vector" not in simulate
        self.role = role

    def start(self, session_id, user_id, country="EG"):
        self.store.start(session_id, user_id, country)

    def handle(self, session_id, text):
        hops, t0 = [], time.perf_counter()

        def hop(name):
            nonlocal t0
            now = time.perf_counter()
            hops.append((name, round((now - t0) * 1000, 1)))
            t0 = now

        # Clean up broken bytes (e.g. half an Arabic letter left by Backspace in some terminals).
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace").replace("\ufffd", "").strip()
        sess = self.store.session(session_id)
        lang = "ar" if re.search(r"[؀-ۿ]", text) else "en"

        # 1. input guard
        clean, pii = guardrails.redact(text)
        flags = [f"pii_redacted:{p}" for p in pii]
        injection = guardrails.is_injection(clean)
        hop("input_guard")
        self.store.add_turn(session_id, "user", clean)
        if injection:
            return self._finish(session_id, Turn(INJECTION_REPLY[lang], flags=flags + ["injection_blocked"],
                                                 hops=hops, provider="guardrails"))

        # 1b. intent router: chit-chat and hand-off never reach retrieval or the LLM
        label = intent.classify(clean)
        hop("intent")
        if label != "task":
            state = {"handoff": "ESCALATED", "bye": "RESOLVED"}.get(label)
            if state:
                self.store.set_state(session_id, state)
            extra = [f"state:{state.lower()}"] if state else []
            return self._finish(session_id, Turn(intent.reply(label, lang), flags=flags + [f"intent:{label}"] + extra,
                                                 hops=hops, provider="intent-router", intent=label))

        # 2. memory: recent turns (+ summary once the chat is long) + pinned facts
        ctx = self.store.context(session_id, summarize=self._summarize if self.gateway.available else None)
        explicit = ORDER_ID.search(clean)
        order_id = f"ORD-{explicit.group(1)}" if explicit else None
        self.store.pin(session_id, order_id=order_id, lang=lang)
        if not order_id and PRONOUN.search(clean) and (REFUND_WORDS.search(clean) or STATUS.search(clean)):
            order_id = ctx["pinned"].get("order_id")
        hop("memory_sql")

        # 3. tools, always through call_tool(): RBAC, audit log, HITL for writes
        turn = Turn("", flags=flags)
        tool_result = None
        if order_id:
            tctx = tools.ToolContext(user_id=sess["user_id"], role=self.role, country=sess["country"])
            self.store.set_state(session_id, "TOOL_CALL")
            wants_status = (STATUS.search(clean) and not REFUND_WORDS.search(clean) and not ACTION.search(clean)
                            and not DAMAGE.search(clean))
            name = "get_order_status" if wants_status else "check_refund_eligibility"
            tool_result = tools.call_tool(name, tctx, self.store, session_id, order_id=order_id)
            turn.tool_calls.append({"tool": name, "args": {"order_id": order_id},
                                    "found": tool_result.get("found", False)})
            self.store.set_state(session_id, "ANSWERING")
            if tool_result.get("error") == "timeout":
                turn.answer, turn.hops = render("busy", lang, order_id=order_id), hops
                turn.flags.append("fallback:tool_timeout")
                return self._finish(session_id, turn)
            if not tool_result.get("found"):
                turn.answer = render("not_found", lang, order_id=order_id)
                turn.flags.append("order_not_found")
                hop("tools")
                turn.hops = hops
                return self._finish(session_id, turn)
            if name == "get_order_status":
                turn.answer = render("status", lang, **tool_result) + (
                    render("delivered_on", lang, **tool_result) if tool_result["delivered_on"] else "")
                hop("tools")
                turn.hops = hops
                return self._finish(session_id, turn)
            if DAMAGE.search(clean):          # damaged / wrong items are not a return-window question
                self.store.set_state(session_id, "ESCALATED")
                src = f"refund-{sess['country'].lower()}{'-ar' if lang == 'ar' else ''}#4"
                turn.answer = render("damaged", lang, **tool_result) + f" [{src}]"
                turn.citations, turn.hops = [src], hops
                turn.flags += ["damage_reported", "state:escalated"]
                hop("tools")
                return self._finish(session_id, turn)
            if ACTION.search(clean):
                hop("tools")
                turn.hops = hops
                return self._finish(session_id, self._refund_request(session_id, tctx, tool_result, turn, lang))
        hop("tools")

        # 4. hybrid retrieval with metadata filters (country, language) and topic boosts
        query = TEAM_WORDS.sub(" ", clean)
        prev_user = [c for r, c in ctx["recent"][:-1] if r == "user"]
        n_tok, own_hints = len(tokens(query)), query_hints(query)
        # Only a real follow-up ("and for a phone?") inherits the previous question.
        follow_up = (n_tok < 4 and FOLLOW_UP.match(clean)) or (n_tok <= 2 and own_hints)
        if follow_up and prev_user:
            query = query + " " + prev_user[-1]
        hints = own_hints or (query_hints(query) if follow_up else set())
        if tool_result and "electronics" in (tool_result.get("source") or ""):
            hints = hints | {"electronics"}
        country = next((c for c, rx in COUNTRY_Q.items() if rx.search(clean)), sess["country"])
        if country != sess["country"]:
            turn.flags.append(f"country_from_question:{country}")
        hits, info = self.retriever.search(query, country, k=config.TOP_K, vector_up=self.vector_up,
                                           hints=frozenset(hints), lang=lang)
        turn.retrieved = [h["id"] for h in hits]
        if info["mode"] != "hybrid":
            turn.flags.append("fallback:bm25_only")
        # In scope if retrieval is confident, or the question clearly names a policy topic.
        relevant = info["best_bm25"] >= config.MIN_BM25 or info["best_cosine"] >= config.MIN_COSINE or bool(hints)
        hop("retrieval")
        if not relevant and not tool_result:
            turn.answer, turn.hops = NO_ANSWER[lang], hops
            turn.flags.append("no_answer")
            return self._finish(session_id, turn)

        # 5. generation through the gateway, extractive answer if no LLM is reachable
        try:
            if not self.gateway.available:
                raise NoProviderAvailable("offline")
            result = self.gateway.generate("answer", self._messages(ctx, clean, hits, tool_result),
                                           budget={"max_tokens": 350}, tenant=sess["user_id"])
            turn.answer, turn.provider = result.text, result.provider
        except NoProviderAvailable:
            turn.answer = self._extractive(hits, tool_result, lang)
            if self.llm_outage or self.gateway.log:
                turn.flags.append("fallback:extractive (LLM unavailable)")
        hop("llm_generate")

        # 6. output guard
        turn.answer, issues = guardrails.check_output(turn.answer, turn.retrieved, used_tool=bool(tool_result))
        turn.flags += [f"output_guard:{i}" for i in issues]
        turn.citations = sorted(set(re.findall(r"\[([\w-]+#\d+)\]", turn.answer)))
        hop("output_guard")
        turn.hops = hops
        return self._finish(session_id, turn)

    # ---------- helpers ----------
    def _finish(self, session_id, turn):
        self.store.add_turn(session_id, "assistant", turn.answer, turn.citations)
        return turn

    def _refund_request(self, session_id, tctx, result, turn, lang):
        src = f" [{result['source']}]" if result.get("source") else ""
        if not result["eligible"]:
            turn.answer = render(result["code"], lang, **result) + src + ORDER_REPLY["request_not_eligible"][lang]
            turn.citations = [result["source"]] if result.get("source") else []
            return turn
        req = tools.call_tool("request_refund", tctx, self.store, session_id,
                              order_id=result["order_id"], reason="customer request")
        turn.answer = render("pending", lang, request_id=req["request_id"], **result) + src
        turn.citations, turn.flags = [result["source"]], turn.flags + ["hitl:pending_approval"]
        turn.tool_calls.append({"tool": "request_refund", "status": req["status"], "request_id": req["request_id"]})
        return turn

    def _messages(self, ctx, question, hits, tool_result):
        excerpts = "\n".join(f"[{h['id']}] ({h['title']} > {h['section']}, v{h['version']}) {h['text']}"
                             for h in hits)
        context = (f"Conversation summary: {ctx['summary'] or 'none'}\nPinned facts: {json.dumps(ctx['pinned'])}\n"
                   f"Order data: {json.dumps(tool_result) if tool_result else 'none'}\nPolicy excerpts:\n{excerpts}")
        msgs = [{"role": "system", "content": SYSTEM_PROMPT + "\n\n" + context}]
        for role, content in ctx["recent"][:-1]:
            msgs.append({"role": role, "content": content})
        msgs.append({"role": "user", "content": question})
        return msgs

    def _summarize(self, older_text):
        try:
            return self.gateway.generate("summary", [
                {"role": "system", "content": "Summarise this support chat in 2 sentences. Keep order ids, "
                                              "countries and what the customer still needs."},
                {"role": "user", "content": older_text}], budget={"max_tokens": 120}).text
        except NoProviderAvailable:
            return None

    @staticmethod
    def _extractive(hits, tool_result, lang):
        """No LLM available: answer from the order data, or quote the best policy passage with its source."""
        if tool_result:
            src = f" [{tool_result['source']}]" if tool_result.get("source") else ""
            return render(tool_result["code"], lang, **tool_result) + src
        top = hits[0]
        sentences = re.split(r"(?<=[.!؟?])\s+", top["text"])
        return f"{' '.join(sentences[:2])} [{top['id']}]"
