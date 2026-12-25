"""Hybrid retrieval: BM25 (keywords) + character-trigram TF-IDF (a cheap stand-in
for dense embeddings), fused with Reciprocal Rank Fusion. Metadata filters keep
only chunks for the user's country, and "vector down" falls back to BM25 only."""
import math
import re
from collections import Counter

STOP = set("""a an the is are was were be to of in on for and or what how do does can i my me you your
it this that with at by from about as if any much long have has will would should please""".split()) | \
    set("في من على عن إلى الى هل ما ماذا كيف هذا هذه أن ان او أو مع لا".split())

AR_DIACRITICS = re.compile(r"[ً-ْـ]")


def normalize(text):
    text = AR_DIACRITICS.sub("", text.lower())
    text = re.sub("[إأآ]", "ا", text).replace("ة", "ه").replace("ى", "ي")
    return text


def tokens(text):
    out = []
    for w in re.findall(r"[\w]+", normalize(text)):
        if w.startswith("ال") and len(w) > 4:   # crude Arabic article stripping
            w = w[2:]
        for suffix in ("ing", "ed", "s"):   # very light English stemming
            if w.isascii() and len(w) > len(suffix) + 3 and w.endswith(suffix) and not w.endswith("ss"):
                w = w[:-len(suffix)]
                break
        if w not in STOP and len(w) > 1:
            out.append(w)
    return out


def trigrams(text):
    t = " " + " ".join(tokens(text)) + " "
    return Counter(t[i:i + 3] for i in range(len(t) - 2))


HINTS = {
    "electronics": "phone mobile laptop tablet headphone earbud watch device electronic camera tv هاتف جوال لابتوب سماعه",
    "refund": "refund return money back swap exchange replace size damaged defective broken wrong استرداد ارجاع مرتجع ارجع ارجعه ترجيع رجوع استبدال تبديل مقاس",
    "shipping": "deliver delivery shipping courier track arrive توصيل شحن",
    "warranty": "warranty guarantee repair ضمان",
}
HINT_TOKENS = {k: set(tokens(v)) for k, v in HINTS.items()}
# "how many days / how long" questions are about the return window section
WINDOW_Q = re.compile(r"how (many days|long)|within how|deadline|last day|\b(swap|exchange)\b|كم يوم|كام يوم|مده|مدة|"
                      r"امتى اخر|استبدال|تبديل", re.I)
# phrases that look like a topic but aren't: a phone *number* is not a device, COD is a payment method
NOT_A_TOPIC = re.compile(r"phone (number|no\.?)|\bphone\b(?=\W{0,3}\[phone\])|\[phone\]|call me|"
                         r"رقم (تليفوني|موبايلي|الموبايل)", re.I)
# "when do I get my money back?" is about how refunds are paid, not the return window
PAYMENT_Q = re.compile(r"money (is |be )?back|refund (take|arrive|reach|come)|when (do|will) i get (my )?(money|refund)|"
                       r"paid (in |by )?cash|فلوسي|الفلوس (هترجع|ترجع)|الاسترداد (هياخد|بياخد)", re.I)
PICKUP_Q = re.compile(r"pick ?up|collect (it|my return)|استلام المرتجع|مندوب.{0,10}(ياخد|يستلم)", re.I)
COD = re.compile(r"cash on delivery|\bcod\b|الدفع عند الاستلام", re.I)


def query_hints(text):
    """Which topics does the question touch? Used to boost matching metadata."""
    text = COD.sub(" refund ", NOT_A_TOPIC.sub(" ", text))
    toks = set(tokens(text))
    hints = {k for k, words in HINT_TOKENS.items() if toks & words}
    if PAYMENT_Q.search(text):
        hints |= {"payment", "refund"}
    elif WINDOW_Q.search(normalize(text)):
        hints.add("window")
    if PICKUP_Q.search(normalize(text)):
        hints |= {"pickup", "refund"}
    return hints


def metadata_boost(chunk, hints, lang=None):
    boost = 0.004 if lang and chunk["lang"] == lang else 0.0      # prefer sources in the user's language
    section = normalize(chunk["section"])
    if "window" in hints and ("window" in section or "مده" in section):
        boost += 0.008
    if "pickup" in hints and ("pickup" in section or "استلام" in section):
        boost += 0.008
    if "payment" in hints and ("paid" in section or "طريقه الاسترداد" in section):
        boost += 0.008
    return boost + _topic_boost(chunk, hints)


def _topic_boost(chunk, hints):
    if "electronics" in hints and chunk["doc_id"].startswith("electronics"):
        return 0.012
    if "refund" in hints and "electronics" not in hints and chunk["category"] == "refund" \
            and not chunk["doc_id"].startswith("electronics"):
        return 0.012
    if chunk["category"] in hints & {"shipping", "warranty"}:
        return 0.012
    return 0.0


class HybridRetriever:
    def __init__(self, chunks):
        self.chunks = chunks
        self.doc_tokens = [tokens(c["title"] + " " + c["section"] + " " + c["text"]) for c in chunks]
        self.avgdl = sum(map(len, self.doc_tokens)) / len(chunks)
        df = Counter(t for toks in self.doc_tokens for t in set(toks))
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        grams = [trigrams(c["section"] + " " + c["text"]) for c in chunks]
        gdf = Counter(g for gs in grams for g in gs)
        self.gidf = {g: math.log(n / d) + 1 for g, d in gdf.items()}
        self.vecs = [self._weigh(gs) for gs in grams]

    def _weigh(self, grams):
        v = {g: c * self.gidf.get(g, 1.0) for g, c in grams.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {g: x / norm for g, x in v.items()}

    def _bm25(self, q, i, k1=1.4, b=0.75):
        toks = self.doc_tokens[i]
        tf, dl = Counter(toks), len(toks)
        return sum(self.idf.get(t, 0) * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * dl / self.avgdl))
                   for t in q if t in tf)

    def search(self, query, country, k=4, vector_up=True, hints=frozenset(), lang=None):
        allowed = [i for i, c in enumerate(self.chunks) if c["country"] in (country, "ALL")]
        q = tokens(query)
        bm = sorted(((self._bm25(q, i), i) for i in allowed), reverse=True)
        lists = [bm]
        if vector_up:
            qv = self._weigh(trigrams(query))
            cos = sorted(((sum(w * self.vecs[i].get(g, 0) for g, w in qv.items()), i) for i in allowed),
                         reverse=True)
            lists.append(cos)
        fused = Counter()
        for ranked in lists:
            for rank, (_, i) in enumerate(ranked):
                fused[i] += 1 / (60 + rank)
        for i in fused:
            fused[i] += metadata_boost(self.chunks[i], hints, lang)
        best_bm25 = bm[0][0] if bm else 0.0
        best_cos = lists[1][0][0] if vector_up and allowed else 0.0
        hits = [dict(self.chunks[i], score=round(s, 4)) for i, s in fused.most_common(k)]
        return hits, {"best_bm25": round(best_bm25, 2), "best_cosine": round(best_cos, 3),
                      "mode": "hybrid" if vector_up else "bm25-only (vector index down)"}
