# Python Coding Standards & AI Agent Instructions

## 1. Core Principles & Style
- **Python Version:** The project supports Python 3.11 to 3.13 (`requires-python` in `pyproject.toml`); write code that runs on 3.11. Use modern syntax (`X | None` instead of `Optional[X]`, built-in generics `list[str]`, `dict[str, Any]`).
- **Formatting & Linting:** Follow PEP 8 with the 150-character line limit set in `pyproject.toml` (Ruff). Keep new lines readable; do not reformat existing code to a shorter limit.
- **Early Returns:** Prefer guard clauses and early returns over deeply nested `if-else` blocks.
- **Immutability:** Default to immutable data structures (`@dataclass(frozen=True, slots=True)`, `tuple`, `frozenset`) unless mutation is explicitly required. Dataclasses live in `src/gst_auto/models/` only (a test enforces this).

## 2. Strict Type Annotations
- **Mandatory Typing:** Every function parameter, return value, and class attribute must have explicit type hints.
- **Avoid `Any`:** Do not use `Any` unless interfacing with untyped external payloads (pandas, JSON); prefer `TypedDict`, `Protocol`, or `dataclass`. Give JSON and pandas values a real type with `cast("dict[str, object]", ...)` at the boundary.
- **Precision:** Use `Literal` for fixed sets of string/int values and `NewType` or custom types for domain identifiers.

## 3. Control Flow & Dispatch Patterns
- **Replace Long `if-elif` Chains:** When branching on keys, commands, or field names (3+ branches), use **dictionary dispatch** or a **decorator-based registry** instead of long `if-elif-else` chains. Example in this repo: `CLEANERS` in `pipeline/bill_edit.py`.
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
- **Structured Data:** Replace raw dictionaries with `@dataclass(frozen=True, slots=True)` or `TypedDict` once data crosses a function boundary.
- **Fail-Fast Validation:** Validate inputs at the boundary. Raise explicit, descriptive `ValueError` or custom domain exceptions rather than silently coercing or dropping invalid records.
- **Money:** Prefer `decimal.Decimal` for new currency, tax and financial code. **Documented exception:** the existing GST amounts, tolerances and totals are `float` rounded to 2 places, with rupee tolerances in Settings (`core/app_settings.py`). Keep that representation consistent inside a calculation; never mix `Decimal` and `float` in one. Moving the GST calculations to `Decimal` is a separate, planned change, not something to do piecemeal.
- **Settings, not constants:** Values an operator or the law can change (tolerances, rates, due days, late-fee caps) are read with `app_settings.number(...)` and friends where they are used, never copied into module constants.

## 5. Error Handling & Logging
- **Specific Exceptions:** Never use bare `except:` or broad `except Exception:` without re-raising or logging full context.
- **Actionable Errors:** Include the offending field name and invalid value in exception messages (e.g., `raise ValueError(f"Invalid state code '{code}': must be 2 digits")`).
- **Logging:** Use `logging.getLogger(__name__)`, never `print()`, in production modules. The only prints are the CLI's help and version text (`cli.py`) and `selftest`. Reports and tables a command shows are logged at INFO (the console shows INFO to stdout and warnings and errors to stderr). Use `logger.exception(...)` or `exc_info=True` when swallowing an error.
- **Audit trail:** Operator actions (approve, freeze, export, send emails, settings changes) are recorded with `log_config.audit("action", key=value)`: identifiers and counts only, never secrets or whole bills. Secrets are masked in the log automatically, but do not rely on that: keep them out of messages.

## 6. Testing & Verification
- **Pytest:** Write unit tests using `pytest` with `@pytest.mark.parametrize` for edge cases, boundary values, and invalid inputs. Read logged output with `caplog` (INFO is enabled for tests in `conftest.py`), not `capsys`.
- **Self-Check Before Output:** Ensure all generated code passes `mypy --strict`, `ruff check` and `pyright` before responding: run `poetry run ruff check src tests`, `poetry run mypy src tests`, `poetry run pyright` and `poetry run pytest -q`. Pylance reads the same `[tool.pyright]` settings, so an editor error means `pyright` fails too. Never use `# type: ignore` to silence a checker; give the value a real type.
