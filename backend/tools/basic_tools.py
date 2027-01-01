import ast
import datetime
import operator


def get_time():
    now = datetime.datetime.now()
    return now.strftime("%H:%M:%S")


def get_date():
    now = datetime.datetime.now()
    return now.strftime("%Y-%m-%d")


# ── Safe calculator ─────────────────────────────────────────────────────
# The old version used Python's eval(). Even with __builtins__ removed,
# eval() can be tricked into running arbitrary code (this is a well-known
# sandbox-escape pattern). Since /chat is reachable by any logged-in user,
# that was a real remote-code-execution risk, not a theoretical one.
#
# Instead, we parse the expression into an Abstract Syntax Tree (a
# structured representation of the math, not runnable code) and only
# allow a fixed whitelist of numbers and math operators. Anything else
# (function calls, variable names, imports, attribute access) is rejected
# before it ever runs.

_ALLOWED_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,   # unary minus, e.g. -5
    ast.UAdd: operator.pos,   # unary plus, e.g. +5
}


def _eval_node(node):
    if isinstance(node, ast.Constant):  # a plain number like 5 or 3.2
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError("Only numbers are allowed")

    if isinstance(node, ast.BinOp):  # e.g. 2 + 3
        op_type = type(node.op)
        if op_type not in _ALLOWED_OPERATORS:
            raise ValueError("Operator not allowed")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        return _ALLOWED_OPERATORS[op_type](left, right)

    if isinstance(node, ast.UnaryOp):  # e.g. -5
        op_type = type(node.op)
        if op_type not in _ALLOWED_OPERATORS:
            raise ValueError("Operator not allowed")
        return _ALLOWED_OPERATORS[op_type](_eval_node(node.operand))

    # Anything else (function calls, names, attribute access, etc.) is
    # rejected. This is what actually closes the security hole.
    raise ValueError("Unsupported expression")


def calculator(expression: str):
    try:
        tree = ast.parse(expression, mode="eval")
        result = _eval_node(tree.body)
        return str(result)
    except ZeroDivisionError:
        return "Cannot divide by zero"
    except Exception:
        return "Invalid expression"
