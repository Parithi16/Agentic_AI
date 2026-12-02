import csv
import ast
import json
import operator
import sqlite3
import time
from pathlib import Path
if __package__:
    from .rag_v2 import retrieve_v2
else:
    from rag_v2 import retrieve_v2

DB_FILE = Path("D:/orders.db")
CATALOG_FILE = Path("D:/catalog.csv")
TOOL_LOG = Path("tool_calls.jsonl")


# --- 1. Safe Math Evaluator (No eval()) ---

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_node(node.operand))
    raise ValueError(f"Unsupported expression element: {type(node).__name__}")


# --- 2. Tool Implementations ---

def get_order(order_id: str) -> dict:
    if not DB_FILE.exists():
        return {"error": "DB_MISSING", "message": f"Database not found at {DB_FILE}."}

    oid = order_id.strip().upper()
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        order = conn.execute(
            """
            SELECT order_id, customer_name, customer_email, company, status,
                   order_date, ship_date, delivery_date, carrier, total
            FROM orders
            WHERE UPPER(order_id) = ?
            """,
            (oid,),
        ).fetchone()

        if not order:
            return {"error": "ORDER_NOT_FOUND", "message": f"Order '{oid}' does not exist."}

        items = conn.execute(
            """
            SELECT sku, product_name, quantity, unit_price, line_total
            FROM order_items
            WHERE UPPER(order_id) = ?
            """,
            (oid,),
        ).fetchall()

        result = dict(order)
        result["items"] = [dict(i) for i in items]
        return result
    finally:
        conn.close()


def check_stock(sku: str) -> dict:
    if not CATALOG_FILE.exists():
        return {"error": "CATALOG_MISSING", "message": f"Catalog not found at {CATALOG_FILE}."}

    target = sku.strip().upper()
    with open(CATALOG_FILE, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if (row.get("sku") or "").strip().upper() == target:
                qty = int(float(row.get("stock") or 0))
                return {
                    "sku": row["sku"],
                    "name": row["name"],
                    "category": row["category"],
                    "unit_price": float(row["unit_price"]),
                    "stock": qty,
                    "in_stock": qty > 0,
                }

    return {"error": "SKU_NOT_FOUND", "message": f"No stock record found for SKU '{target}'."}


def search_catalog(query: str, filters: dict | None = None) -> dict:
    if not CATALOG_FILE.exists():
        return {"error": "CATALOG_MISSING", "message": f"Catalog not found at {CATALOG_FILE}."}

    q = query.strip().lower()
    filters = filters or {}
    matches = []

    with open(CATALOG_FILE, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            haystack = " ".join(str(v) for v in row.values()).lower()
            if q and q not in haystack:
                continue
            if "category" in filters and filters["category"].lower() not in (row.get("category") or "").lower():
                continue
            if "max_price" in filters:
                try:
                    if float(row["unit_price"]) > float(filters["max_price"]):
                        continue
                except (ValueError, KeyError):
                    pass
            matches.append(row)
            if len(matches) >= 5:
                break

    return {"query": query, "filters": filters, "count": len(matches), "results": matches}


def calculate(expression: str) -> dict:
    expr = expression.strip()
    try:
        tree = ast.parse(expr, mode="eval")
        result = _eval_node(tree.body)
        return {"expression": expr, "result": round(result, 4)}
    except Exception as e:
        return {"error": "INVALID_EXPRESSION", "message": f"Could not evaluate '{expr}': {e}"}


def search_policies(query: str) -> dict:
    hits = retrieve_v2(query, k=5)
    if not hits:
        return {"error": "EMPTY_INDEX", "message": "Policy index is empty. Run `desk ingest` first."}
    return {
        "query": query,
        "chunks": [
            {
                "id": h["id"],
                "source": h["source"],
                "effective_date": h["effective_date"],
                "text": h["text"],
            }
            for h in hits
        ],
    }


# --- 3. OpenAI Tool Schemas ---

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": (
                "Look up live status, customer, company, dates, carrier, total, and line items "
                "for a single Meridian order ID (e.g., 'MS-10422'). Use this whenever the user asks "
                "where an order is or its current status."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "Exact Meridian order ID, e.g. 'MS-10422'.",
                    }
                },
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_stock",
            "description": (
                "Check current inventory count and unit price for an exact product SKU "
                "(e.g., 'MS-VLV-0200'). Use this before promising availability."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sku": {
                        "type": "string",
                        "description": "Exact Meridian product SKU, e.g. 'MS-VLV-0200'.",
                    }
                },
                "required": ["sku"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_catalog",
            "description": (
                "Search Meridian's product catalog by keyword, description, or SKU, with optional "
                "category or max_price filters. Returns up to 5 matching products."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keyword, product name, or SKU."},
                    "filters": {
                        "type": "object",
                        "description": "Optional filters.",
                        "properties": {
                            "category": {"type": "string"},
                            "max_price": {"type": "number"},
                        },
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": (
                "Evaluate an arithmetic expression deterministically (+, -, *, /, **, parentheses). "
                "ALWAYS use this for totals, bulk discounts, percentages, or unit-price math instead of mental arithmetic."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Pure math expression with no currency symbols, e.g. '340 * 1875 * (1 - 0.12)'.",
                    }
                },
                "required": ["expression"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_policies",
            "description": (
                "Search Meridian Supply's official policy documents (returns, warranty, shipping, "
                "bulk discounts, cancellations, delays, export compliance). Returns cited chunks with effective dates."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Standalone search query for policy lookup."}
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_REGISTRY = {
    "get_order": get_order,
    "check_stock": check_stock,
    "search_catalog": search_catalog,
    "calculate": calculate,
    "search_policies": search_policies,
}


# --- 4. Dispatcher + Validation + Logging ---

def execute_tool(name: str, raw_arguments: str) -> str:
    """Validate arguments, run the tool safely, log the call, and return JSON string."""
    t0 = time.time()
    fn = TOOL_REGISTRY.get(name)
    if not fn:
        result = {"error": "UNKNOWN_TOOL", "message": f"Tool '{name}' is not registered."}
    else:
        try:
            args = json.loads(raw_arguments) if raw_arguments else {}
            if not isinstance(args, dict):
                raise ValueError("Arguments must be a JSON object.")
            result = fn(**args)
        except Exception as e:
            result = {"error": "TOOL_EXECUTION_ERROR", "message": f"{type(e).__name__}: {e}"}

    elapsed_ms = round((time.time() - t0) * 1000, 1)
    log_entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tool": name,
        "raw_args": raw_arguments,
        "elapsed_ms": elapsed_ms,
        "ok": "error" not in result,
    }
    with open(TOOL_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry) + "\n")

    return json.dumps(result)