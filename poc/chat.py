"""Command-line chat with the Refund & Policy assistant.

    python poc/chat.py                      # customer u_1001 in Egypt
    python poc/chat.py --user u_2002 --country SA
    python poc/chat.py --trace              # show hop-by-hop latency, tools and citations
    python poc/chat.py --simulate vector    # vector index outage -> BM25 only
    python poc/chat.py --simulate llm       # LLM outage -> extractive answers
"""
import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import readline  # noqa: F401  proper line editing: Backspace removes a whole Arabic letter, not half of it
except ImportError:  # e.g. Windows Python without readline
    pass
# Never crash on odd terminal encodings: broken bytes become a replacement character.
sys.stdin.reconfigure(errors="replace")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from assistant.orchestrator import Assistant  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="u_1001")
    ap.add_argument("--country", default="EG", choices=["EG", "SA"])
    ap.add_argument("--role", default="customer", choices=["customer", "support_agent"])
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--simulate", action="append", default=[], choices=["vector", "llm"])
    args = ap.parse_args()

    bot = Assistant(simulate=args.simulate, role=args.role)
    session = f"s-{uuid.uuid4().hex[:8]}"
    bot.start(session, args.user, args.country)
    mode = ", ".join(bot.gateway.chain) or "offline (extractive answers)"
    print(f"Rawaj refund assistant | user {args.user} ({args.country}, {args.role}) | LLM: {mode}")
    print("Type a question, /history for the stored conversation, /audit for tool calls, or /quit.\n")

    while True:
        try:
            text = input("you > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/audit":
            for row in bot.store.db.execute("SELECT tool, args, outcome, ms FROM audit_log WHERE session_id=?",
                                            (session,)):
                print("  ", row)
            continue
        if text == "/history":
            for n, role, content in bot.store.turns(session):
                print(f"  {n:>2} {role:9} {content}")
            continue
        try:
            turn = bot.handle(session, text)
        except Exception as e:  # one bad message should never end the chat
            print(f"bot > Sorry, something went wrong with that message ({type(e).__name__}). Please try again.\n")
            continue
        print(f"bot > {turn.answer}\n")
        if args.trace:
            total = sum(ms for _, ms in turn.hops)
            print("      hops: " + " | ".join(f"{n} {ms}ms" for n, ms in turn.hops) + f" | total {total:.1f}ms")
            print(f"      provider: {turn.provider} | citations: {turn.citations or '-'} | "
                  f"tools: {turn.tool_calls or '-'} | flags: {turn.flags or '-'}\n")


if __name__ == "__main__":
    main()
