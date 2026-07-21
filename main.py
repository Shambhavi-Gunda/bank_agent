"""
CLI entry point.

Usage:
    # Full pipeline from a file: parse, categorize, summarize, save categorized CSV
    python main.py statement.pdf
    python main.py statement.csv
    python main.py notes.txt                      # plain-text file of prose transactions

    # Full pipeline from a typed/pasted paragraph instead of a file
    python main.py --text "On June 1 I got my salary of 50000. I spent 2000 on groceries and 500 on Swiggy."

    # After the pipeline runs, drop into an interactive Q&A loop
    python main.py statement.pdf --chat
    python main.py --text "..." --chat

Requires GROQ_API_KEY to be set in the environment for LLM-assisted
categorization, narrative summaries, and chat (free key at
https://console.groq.com/keys). Without it, the pipeline still runs on
PDF/CSV input using rule-based categorization and a template summary
(--text mode always needs the LLM, since it does the extraction itself).
"""
import argparse
import csv
import sys
from pathlib import Path

from agent import BankStatementAgent


def save_categorized_csv(agent: BankStatementAgent, out_path: str):
    with open(out_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "description", "amount", "category", "subcategory", "confidence"])
        for t in sorted(agent.transactions, key=lambda t: t.date):
            writer.writerow([t.date.isoformat(), t.description, t.amount, t.category, t.subcategory or "", t.confidence])


def print_summary(stats):
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(stats["narrative"])
    print(f"\nPeriod: {stats['period']['start']} to {stats['period']['end']}")
    print(f"Transactions: {stats['transaction_count']}")
    print(f"Total income:  ₹{stats['total_income']:,.2f}")
    print(f"Total expense: ₹{stats['total_expense']:,.2f}")
    print(f"Net savings:   ₹{stats['net_savings']:,.2f}")
    print("\nTop categories:")
    for cat, amt in list(stats["by_category"].items())[:8]:
        print(f"  {cat:<32} ₹{amt:,.2f}")


def chat_loop(agent: BankStatementAgent):
    print("\nEnter chat mode. Ask questions about your statement (type 'exit' to quit).")
    while True:
        try:
            user_input = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user_input.lower() in ("exit", "quit"):
            break
        if not user_input:
            continue
        reply = agent.chat(user_input)
        print(f"Agent: {reply}")


def main():
    parser = argparse.ArgumentParser(description="AI-powered bank statement analyzer")
    parser.add_argument("statement", nargs="?", default=None, help="Path to a .pdf, .csv, or .txt statement file")
    parser.add_argument("--text", default=None, help="A typed/pasted paragraph describing transactions, instead of a file")
    parser.add_argument("--chat", action="store_true", help="Start an interactive Q&A session after analysis")
    parser.add_argument("--out", default=None, help="Output path for categorized CSV (default: statement_categorized.csv)")
    args = parser.parse_args()

    if not args.statement and not args.text:
        print("Provide either a file path or --text \"...\". See --help.", file=sys.stderr)
        sys.exit(1)
    if args.statement and args.text:
        print("Provide either a file path or --text, not both.", file=sys.stderr)
        sys.exit(1)
    if args.statement and not Path(args.statement).exists():
        print(f"File not found: {args.statement}", file=sys.stderr)
        sys.exit(1)

    agent = BankStatementAgent()

    if args.text:
        print("Extracting transactions from text...")
        stats = agent.run_pipeline_text(args.text)
        out_path = args.out or "text_input_categorized.csv"
    else:
        print(f"Loading and analyzing {args.statement} ...")
        stats = agent.run_pipeline(args.statement)
        out_path = args.out or str(Path(args.statement).with_suffix("")) + "_categorized.csv"

    print_summary(stats)
    save_categorized_csv(agent, out_path)
    print(f"\nCategorized transactions saved to: {out_path}")

    if args.chat:
        chat_loop(agent)


if __name__ == "__main__":
    main()
