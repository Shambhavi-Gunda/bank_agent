"""
BankStatementAgent — the agentic layer.

This is what makes the system "agentic" rather than a fixed script: instead of
always running parse -> categorize -> summarize in a hard-coded order, the
agent exposes those steps (plus ad-hoc query tools) to the LLM as tools, and
lets it decide what to call and in what order based on the user's request and
the results it gets back. This means the same agent can:

  - Run the full pipeline end-to-end when asked to "analyze my statement"
  - Answer free-form follow-up questions ("how much did I spend on dining in
    March?") by calling query/aggregation tools instead of re-reading raw text
  - Ask for clarification or explain what it did

For deterministic/scripted use (e.g. a nightly batch job), use
`agent.run_pipeline(file_path)` directly instead of the chat loop — it runs
the same steps without any LLM round-trips (except one categorization call)
and is faster/cheaper.

Uses Groq's free, OpenAI-compatible API — get a free key at
https://console.groq.com/keys and set GROQ_API_KEY in your environment.
"""
import json
from pathlib import Path
from typing import List, Dict, Any, Optional

from models import Transaction
from extractors.pdf_extractor import PDFExtractor
from extractors.csv_extractor import CSVExtractor
from extractors.text_extractor import TextExtractor
from categorizer import Categorizer, CATEGORIES
from summarizer import Summarizer
from llm_client import get_client, MODEL

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "load_statement",
            "description": "Parse a bank statement file (PDF or CSV) into transactions and categorize them. Must be called before any other tool.",
            "parameters": {
                "type": "object",
                "properties": {"file_path": {"type": "string", "description": "Path to the .pdf or .csv statement file"}},
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_statement_text",
            "description": "Parse a free-form paragraph of text describing income/spending (not a file) into transactions and categorize them. Use this instead of load_statement when the user pastes or types a description rather than naming a file.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "The paragraph describing transactions"}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_summary_stats",
            "description": "Get aggregate statistics for the currently loaded statement: totals, per-category breakdown, per-month breakdown, top merchants.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_transactions",
            "description": "Filter and list individual transactions from the currently loaded statement by category, month, keyword in description, and/or amount range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Exact category name to filter by, e.g. 'Dining/Food Delivery'"},
                    "month": {"type": "string", "description": "Month in YYYY-MM format"},
                    "keyword": {"type": "string", "description": "Case-insensitive substring to search for in the transaction description"},
                    "min_amount": {"type": "number", "description": "Minimum absolute transaction amount"},
                    "max_amount": {"type": "number", "description": "Maximum absolute transaction amount"},
                    "limit": {"type": "integer", "description": "Max number of transactions to return (default 25)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compute_total",
            "description": "Compute a sum of transaction amounts, optionally filtered by category, month, and/or type (income/expense). Use this for questions like 'how much did I spend on X' rather than summing query_transactions results yourself.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "month": {"type": "string", "description": "YYYY-MM"},
                    "transaction_type": {"type": "string", "enum": ["income", "expense"]},
                },
            },
        },
    },
]

SYSTEM_PROMPT = """You are a bank statement analysis agent. You help users understand their \
finances by parsing statements, categorizing transactions, and answering questions.

Guidelines:
- Always call load_statement first if no statement has been loaded yet and the user references a file. \
If the user instead pastes or types a paragraph describing their transactions (no file), call \
load_statement_text with that text instead.
- For broad requests ("analyze this statement", "give me a summary"), call get_summary_stats and \
present the key numbers clearly (income, expenses, net savings, top categories) in plain language.
- For specific questions ("how much on X", "did I spend more in March or April"), prefer compute_total \
over manually summing query_transactions results.
- Use query_transactions when the user wants to see individual transactions, not just totals.
- Cite concrete numbers from tool results. Never guess or fabricate amounts.
- Keep responses concise and use rupee (₹) or the currency implied by the data.
- Do NOT use markdown formatting (no **bold**, no bullet lists, no headers) — replies are shown as plain text, so write in plain prose sentences.

The valid transaction categories are: {categories}. When filtering by category in \
query_transactions or compute_total, use the exact category name from this list \
(the match is partially forgiving, but exact names are more reliable).
"""
SYSTEM_PROMPT = SYSTEM_PROMPT.format(categories=", ".join(CATEGORIES))


class BankStatementAgent:
    def __init__(self, use_llm_categorization: bool = True):
        self.client = get_client()
        if self.client is None:
            raise RuntimeError(
                "GROQ_API_KEY environment variable is not set (or the 'groq' "
                "package isn't installed). Get a free key at "
                "https://console.groq.com/keys"
            )
        self.pdf_extractor = PDFExtractor()
        self.csv_extractor = CSVExtractor()
        self.text_extractor = TextExtractor()
        self.categorizer = Categorizer(use_llm_fallback=use_llm_categorization)
        self.summarizer = Summarizer(use_llm_narrative=True)
        self.transactions: List[Transaction] = []
        self._conversation: List[Dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]

    # ---------------------------------------------------------------- #
    # Deterministic pipeline (no LLM round-trips, use for batch jobs)
    # ---------------------------------------------------------------- #
    def run_pipeline(self, file_path: str) -> Dict[str, Any]:
        load_result = self._load(file_path)
        self._seed_loaded_context(load_result)
        stats = self.summarizer.build_stats(self.transactions)
        stats["narrative"] = self.summarizer.narrative(stats)
        return stats

    def run_pipeline_text(self, text: str) -> Dict[str, Any]:
        load_result = self._load_text(text)
        self._seed_loaded_context(load_result)
        stats = self.summarizer.build_stats(self.transactions)
        stats["narrative"] = self.summarizer.narrative(stats)
        return stats

    def _seed_loaded_context(self, load_result: Dict[str, Any]) -> None:
        """Records in the chat history that a statement is already loaded, so
        a subsequent chat() call doesn't ask the user to upload it again."""
        self._conversation.append(
            {
                "role": "system",
                "content": (
                    "A statement has already been loaded and categorized: "
                    f"{load_result['transaction_count']} transactions from "
                    f"{load_result['date_range'][0]} to {load_result['date_range'][1]}. "
                    "Do NOT call load_statement or load_statement_text again unless the "
                    "user explicitly provides a new file or new text. Use get_summary_stats, "
                    "query_transactions, or compute_total directly to answer questions."
                ),
            }
        )

    # ---------------------------------------------------------------- #
    # Agentic chat interface
    # ---------------------------------------------------------------- #
    def chat(self, user_message: str) -> str:
        """Send a message to the agent, executing any tool calls it makes,
        and return its final natural-language reply."""
        self._conversation.append({"role": "user", "content": user_message})

        while True:
            response = self.client.chat.completions.create(
                model=MODEL,
                max_tokens=1500,
                tools=TOOLS,
                messages=self._conversation,
            )
            message = response.choices[0].message
            assistant_msg = {"role": "assistant", "content": message.content}
            if message.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in message.tool_calls
                ]
            self._conversation.append(assistant_msg)

            if not message.tool_calls:
                return (message.content or "").strip()

            for tc in message.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                result = self._dispatch_tool(tc.function.name, args)
                self._conversation.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result, default=str),
                    }
                )

    def _dispatch_tool(self, name: str, tool_input: Dict[str, Any]) -> Any:
        try:
            if name == "load_statement":
                return self._load(tool_input["file_path"])
            elif name == "load_statement_text":
                return self._load_text(tool_input["text"])
            elif name == "get_summary_stats":
                return self.summarizer.build_stats(self.transactions)
            elif name == "query_transactions":
                return self._query_transactions(**tool_input)
            elif name == "compute_total":
                return self._compute_total(**tool_input)
            else:
                return {"error": f"Unknown tool {name}"}
        except Exception as exc:
            return {"error": str(exc)}

    # ---------------------------------------------------------------- #
    # Tool implementations
    # ---------------------------------------------------------------- #
    def _load(self, file_path: str) -> Dict[str, Any]:
        ext = Path(file_path).suffix.lower()
        if ext == ".pdf":
            transactions = self.pdf_extractor.extract(file_path)
        elif ext == ".csv":
            transactions = self.csv_extractor.extract(file_path)
        elif ext == ".txt":
            with open(file_path, "r", encoding="utf-8") as f:
                transactions = self.text_extractor.extract(f.read(), source_name=Path(file_path).name)
        else:
            raise ValueError(f"Unsupported file type: {ext}. Use .pdf, .csv, or .txt")

        if not transactions:
            raise ValueError("No transactions could be extracted from this file.")

        self.transactions = self.categorizer.categorize(transactions)
        return {
            "status": "loaded",
            "transaction_count": len(self.transactions),
            "date_range": [
                min(t.date for t in self.transactions).isoformat(),
                max(t.date for t in self.transactions).isoformat(),
            ],
        }

    def _load_text(self, text: str) -> Dict[str, Any]:
        transactions = self.text_extractor.extract(text)
        if not transactions:
            raise ValueError("No transactions could be extracted from that text.")

        self.transactions = self.categorizer.categorize(transactions)
        return {
            "status": "loaded",
            "transaction_count": len(self.transactions),
            "date_range": [
                min(t.date for t in self.transactions).isoformat(),
                max(t.date for t in self.transactions).isoformat(),
            ],
        }

    def _query_transactions(
        self,
        category: Optional[str] = None,
        month: Optional[str] = None,
        keyword: Optional[str] = None,
        min_amount: Optional[float] = None,
        max_amount: Optional[float] = None,
        limit: int = 25,
    ) -> Dict[str, Any]:
        results = self.transactions
        if category:
            cat_lower = category.lower()
            results = [
                t for t in results
                if cat_lower in t.category.lower() or t.category.lower() in cat_lower
            ]
        if month:
            results = [t for t in results if t.date.strftime("%Y-%m") == month]
        if keyword:
            kw = keyword.lower()
            results = [t for t in results if kw in t.description.lower()]
        if min_amount is not None:
            results = [t for t in results if abs(t.amount) >= min_amount]
        if max_amount is not None:
            results = [t for t in results if abs(t.amount) <= max_amount]

        return {
            "matched_count": len(results),
            "transactions": [t.to_dict() for t in results[:limit]],
        }

    def _compute_total(
        self,
        category: Optional[str] = None,
        month: Optional[str] = None,
        transaction_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        results = self.transactions
        if category:
            cat_lower = category.lower()
            results = [
                t for t in results
                if cat_lower in t.category.lower() or t.category.lower() in cat_lower
            ]
        if month:
            results = [t for t in results if t.date.strftime("%Y-%m") == month]
        if transaction_type == "income":
            results = [t for t in results if t.is_income]
        elif transaction_type == "expense":
            results = [t for t in results if t.is_expense]

        total = sum(t.amount for t in results)
        return {
            "total": round(total, 2),
            "absolute_total": round(abs(total), 2),
            "matched_count": len(results),
        }