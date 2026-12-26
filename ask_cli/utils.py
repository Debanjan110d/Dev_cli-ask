"""Safe, zero-dependency local developer utilities (no API calls, no eval())."""

from __future__ import annotations

import ast
import base64
import binascii
import hashlib
import math
import operator
import urllib.parse
import uuid as _uuid

_BINARY_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_MAX_EXPR_LENGTH = 200
_MAX_EXPONENT = 1000
_MAX_AST_NODES = 64

_ALLOWED_HASH_ALGOS = frozenset({"sha256", "sha512", "sha1", "md5", "blake2b"})
_ALLOWED_CODECS = frozenset({"base64", "url", "hex"})


class UtilityError(ValueError):
    """Raised when a local utility receives invalid or unsafe input."""


def _count_nodes(node: ast.AST) -> int:
    return sum(1 for _ in ast.walk(node))


def _eval_node(node: ast.AST) -> int | float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        operand = _eval_node(node.operand)
        return _UNARY_OPS[type(node.op)](operand)
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPS:
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_EXPONENT:
            raise UtilityError(f"Exponent too large (max magnitude {_MAX_EXPONENT}).")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise UtilityError("Division by zero.")
        result = _BINARY_OPS[type(node.op)](left, right)
        if isinstance(result, float) and (math.isnan(result) or math.isinf(result)):
            raise UtilityError("Calculation overflowed or produced an invalid number.")
        return result
    raise UtilityError("Unsupported expression. Only numbers and +, -, *, /, //, %, **, () are allowed.")


def safe_calculate(expression: str) -> str:
    """Safely evaluate a basic arithmetic expression using AST (never uses eval())."""
    cleaned = expression.strip()
    if not cleaned:
        raise UtilityError("Expression cannot be empty.")
    if len(cleaned) > _MAX_EXPR_LENGTH:
        raise UtilityError(f"Expression is too long (max {_MAX_EXPR_LENGTH} characters).")
    # Allow `^` as human-friendly shorthand for exponentiation? Keep explicit `**`
    # to avoid bitwise-XOR confusion; clearly reject unsupported characters.
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise UtilityError("Invalid arithmetic expression syntax.") from exc

    if _count_nodes(tree) > _MAX_AST_NODES:
        raise UtilityError("Expression is too complex.")

    value = _eval_node(tree.body)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.12g}"
    return str(value)


def generate_uuid() -> str:
    """Generate a random RFC 4122 UUID4."""
    return str(_uuid.uuid4())


def hash_text(text: str, algorithm: str = "sha256") -> str:
    """Hash UTF-8 text using an allowlisted hashlib algorithm."""
    algo = algorithm.strip().lower()
    if algo not in _ALLOWED_HASH_ALGOS:
        allowed = ", ".join(sorted(_ALLOWED_HASH_ALGOS))
        raise UtilityError(f"Unsupported hash algorithm '{algorithm}'. Choose one of: {allowed}.")
    digest = hashlib.new(algo)
    digest.update(text.encode("utf-8"))
    return digest.hexdigest()


def encode_text(text: str, codec: str = "base64") -> str:
    """Encode UTF-8 text using base64, url, or hex."""
    mode = codec.strip().lower()
    if mode not in _ALLOWED_CODECS:
        allowed = ", ".join(sorted(_ALLOWED_CODECS))
        raise UtilityError(f"Unsupported encoding '{codec}'. Choose one of: {allowed}.")
    raw = text.encode("utf-8")
    if mode == "base64":
        return base64.b64encode(raw).decode("ascii")
    if mode == "url":
        return urllib.parse.quote(text, safe="")
    return raw.hex()


def decode_text(text: str, codec: str = "base64") -> str:
    """Decode base64, url, or hex into UTF-8 text with strict validation."""
    mode = codec.strip().lower()
    if mode not in _ALLOWED_CODECS:
        allowed = ", ".join(sorted(_ALLOWED_CODECS))
        raise UtilityError(f"Unsupported decoding '{codec}'. Choose one of: {allowed}.")
    cleaned = text.strip()
    if mode == "base64":
        try:
            raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
            return raw.decode("utf-8")
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            raise UtilityError("Invalid base64 input.") from exc
    if mode == "url":
        return urllib.parse.unquote(text)
    try:
        raw = bytes.fromhex(cleaned)
        return raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise UtilityError("Invalid hex input.") from exc
