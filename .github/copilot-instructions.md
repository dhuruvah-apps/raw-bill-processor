# Python Coding Standards & AI Agent Instructions

## 1. Core Principles & Style
- **Python Version:** Target Python 3.12+. Use modern syntax (`X | None` instead of `Optional[X]`, built-in generics `list[str]`, `dict[str, Any]`).
- **Formatting & Linting:** Follow PEP 8 with an 88-character line limit (Ruff / Black compatible).
- **Early Returns:** Prefer guard clauses and early returns over deeply nested `if-else` blocks.
- **Immutability:** Default to immutable data structures (`@dataclass(frozen=True)`, `tuple`, `frozenset`) unless mutation is explicitly required.

## 2. Strict Type Annotations
- **Mandatory Typing:** Every function parameter, return value, and class attribute must have explicit type hints.
- **Avoid `Any`:** Do not use `Any` unless interfacing with untyped external payloads; prefer `TypedDict`, `Protocol`, or `dataclass`.
- **Precision:** Use `Literal` for fixed sets of string/int values and `NewType` or custom types for domain identifiers.

## 3. Control Flow & Dispatch Patterns
- **Replace Long `if-elif` Chains:** When branching on keys, commands, or field names (3+ branches), use **dictionary dispatch** or a **decorator-based registry** instead of long `if-elif-else` chains.
- **Registry Pattern Example:**
  ```python
  from collections.abc import Callable
  from typing import Any

  Handler = Callable[[Any], Any]
  REGISTRY: dict[str, Handler] = {}

  def register(key: str) -> Callable[[Handler], Handler]:
      def decorator(fn: Handler) -> Handler:
          REGISTRY[key] = fn
          return fn
      return decorator
  ```
- **Pattern Matching:** Use structural `match-case` only when matching complex nested shapes or multiple attributes simultaneously.

## 4. Data Modeling & Validation
- **Structured Data:** Replace raw dictionaries with `@dataclass(slots=True)` or `TypedDict` once data crosses a function boundary.
- **Fail-Fast Validation:** Validate inputs at the boundary. Raise explicit, descriptive `ValueError` or custom domain exceptions rather than silently coercing or dropping invalid records.
- **Decimal for Money:** Always use `decimal.Decimal` (never `float`) for currency, tax, and financial calculations.

## 5. Error Handling & Logging
- **Specific Exceptions:** Never use bare `except:` or broad `except Exception:` without re-raising or logging full context.
- **Actionable Errors:** Include the offending field name and invalid value in exception messages (e.g., `raise ValueError(f"Invalid state code '{code}': must be 2 digits")`).
- **Logging:** Use the standard `logging` module instead of `print()` in production modules.

## 6. Testing & Verification
- **Pytest:** Write unit tests using `pytest` with `@pytest.mark.parametrize` for edge cases, boundary values, and invalid inputs.
- **Self-Check Before Output:** Ensure all generated code passes `mypy --strict` and `ruff check` mentally before responding.
