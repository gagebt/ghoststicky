#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATHS = (REPO_ROOT / "sticky_notes.pyw",)

ALLOWED_DELETE_INSERT_FUNCTIONS = {
    "__init__",
    "_replace_offsets",
    "_migrate_loaded_legacy_formatting_to_markdown",
}
ALLOWED_WINDOW_AFTER_FUNCTIONS = {
    "_schedule_focus_sync",
    "_schedule_window_callback",
    "_schedule_idle_window_callback",
    "_cancel_pending_focus_work",
    "_cancel_pending_text_focus",
    "_cancel_tracked_window_callback",
    "_schedule_text_focus",
}
TOGGLE_FUNCTIONS = {
    "_toggle_bold",
    "_toggle_italic",
    "_toggle_underline",
    "_toggle_strikethrough",
}
WRAPPER_LITERAL_TOKENS = {
    "**",
    "*",
    "_",
    "~~",
    "<strong>",
    "</strong>",
    "<b>",
    "</b>",
    "<em>",
    "</em>",
    "<i>",
    "</i>",
    "<u>",
    "</u>",
    "<ins>",
    "</ins>",
    "<del>",
    "</del>",
    "<s>",
    "</s>",
    "<strike>",
    "</strike>",
}
GRANDFATHERED_TCLERROR_PASS_COUNTS = {
    (REPO_ROOT / "sticky_notes.pyw").resolve(): 15,
}
MODE_FLAG_MUTATOR_FUNCTIONS = {
    "__init__",
    "_clear_nonediting_preview_intent",
    "_enter_editor_intent",
    "_enter_nonediting_preview_intent",
    "_enter_collapsed_intent",
    "_enter_expanded_intent",
}
MODE_FLAG_PUBLIC_ATTRS = {
    "controls_visible",
    "passive_header_reopen_active",
    "active_preview_mode_active",
}
MODE_FLAG_PRIVATE_ATTRS = {
    "_controls_visible",
    "_passive_header_reopen_active",
    "_active_preview_mode_active",
}
MODE_FLAG_PRIVATE_MUTATOR_FUNCTIONS = {"__init__"}
# R007: a modal dialog is never an error channel. On an unattended machine it
# waits forever for a click and holds the event loop and the pending save behind
# it, so errors go to the tray balloon, the deferred banner and the log instead.
# Only a deliberate confirmation gate in front of a destructive action is allowed,
# listed here as (enclosing function, messagebox attribute) so it survives edits
# that move line numbers.
ALLOWED_MESSAGEBOX_CALLS = {
    ("prompt_restore_backup_copy", "askyesno"),
}
MESSAGEBOX_MODULE_NAMES = {"messagebox"}


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    code: str
    message: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: {self.code}: {self.message}"


def _attribute_chain(node: ast.AST) -> tuple[str, ...]:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
    return tuple(reversed(parts))


def _call_chain(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Call):
        return _attribute_chain(node.func)
    return ()


def _iter_assignment_targets(node: ast.AST):
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    elif isinstance(node, ast.Delete):
        targets = node.targets
    else:
        targets = []
    for target in targets:
        yield from _flatten_assignment_target(target)


def _flatten_assignment_target(node: ast.AST):
    if isinstance(node, (ast.Tuple, ast.List)):
        for item in node.elts:
            yield from _flatten_assignment_target(item)
        return
    yield node


def _contains_wrapper_literal(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            if child.value in WRAPPER_LITERAL_TOKENS:
                return True
    return False


def _exception_name(node: ast.AST | None) -> str:
    if node is None:
        return ""
    chain = _attribute_chain(node)
    if chain:
        return ".".join(chain)
    return ""


def _handler_catches_tcl_error(node: ast.ExceptHandler) -> bool:
    exception_type = node.type
    if isinstance(exception_type, ast.Tuple):
        return any(_exception_name(item).endswith("TclError") for item in exception_type.elts)
    return _exception_name(exception_type).endswith("TclError")


def _handler_is_pass_only(node: ast.ExceptHandler) -> bool:
    return len(node.body) == 1 and isinstance(node.body[0], ast.Pass)


def _is_atomic_text_edit_with(node: ast.With) -> bool:
    for item in node.items:
        chain = _call_chain(item.context_expr)
        if len(chain) >= 2 and chain[-1] == "_atomic_text_edit" and chain[0] == "self":
            return True
    return False


def _has_text_delete_insert_pair(node: ast.AST) -> tuple[bool, bool]:
    has_text_delete = False
    has_text_insert = False
    for child in ast.walk(node):
        chain = _call_chain(child)
        if len(chain) >= 3 and chain[-2:] == ("text", "delete") and chain[0] == "self":
            has_text_delete = True
        if len(chain) >= 3 and chain[-2:] == ("text", "insert") and chain[0] == "self":
            has_text_insert = True
    return has_text_delete, has_text_insert


def _has_atomic_text_edit_pair(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.With) and _is_atomic_text_edit_with(child):
            has_text_delete, has_text_insert = _has_text_delete_insert_pair(child)
            if has_text_delete and has_text_insert:
                return True
    return False


class RuleVisitor(ast.NodeVisitor):
    def __init__(self, path: Path) -> None:
        self.path = path
        self.violations: list[Violation] = []
        self.current_function: str | None = None
        self.tcl_error_pass_handlers: list[ast.ExceptHandler] = []
        self.messagebox_names: set[str] = set(MESSAGEBOX_MODULE_NAMES)

    def add(self, node: ast.AST, code: str, message: str) -> None:
        self.violations.append(
            Violation(
                path=self.path,
                line=getattr(node, "lineno", 1),
                code=code,
                message=message,
            )
        )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        previous_function = self.current_function
        self.current_function = node.name
        self._check_function_scope(node)
        self.generic_visit(node)
        self.current_function = previous_function

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)  # type: ignore[arg-type]

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is None:
            self.add(node, "R001", "bare except is forbidden; catch a specific exception")
        if _handler_catches_tcl_error(node) and _handler_is_pass_only(node):
            self.tcl_error_pass_handlers.append(node)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "tkinter.messagebox" and alias.asname:
                self.messagebox_names.add(alias.asname)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            if module == "tkinter.messagebox":
                # Importing the functions directly would hide every call from the
                # attribute check below, so the import itself is the violation.
                self.add(node, "R007", "import the messagebox module, not its dialog functions")
            elif alias.name == "messagebox":
                self.messagebox_names.add(alias.asname or alias.name)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        chain = _call_chain(node)
        if (
            len(chain) >= 3
            and chain[-2:] in {("window", "after"), ("window", "after_idle")}
            and chain[0] == "self"
            and self.current_function not in ALLOWED_WINDOW_AFTER_FUNCTIONS
        ):
            self.add(node, "R003", "self.window.after/after_idle must route through scheduling helpers")
        self._check_blocking_dialog(node, chain)
        self._check_mode_flag_setattr(node, chain)
        self.generic_visit(node)

    def _check_blocking_dialog(self, node: ast.Call, chain: tuple[str, ...]) -> None:
        if len(chain) < 2 or chain[-2] not in self.messagebox_names:
            return
        if (self.current_function, chain[-1]) in ALLOWED_MESSAGEBOX_CALLS:
            return
        self.add(
            node,
            "R007",
            f"messagebox.{chain[-1]} blocks; deliver errors through _notify_user and log_event",
        )

    def visit_Assign(self, node: ast.Assign) -> None:
        self._check_mode_flag_targets(node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._check_mode_flag_targets(node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._check_mode_flag_targets(node)
        self.generic_visit(node)

    def visit_Delete(self, node: ast.Delete) -> None:
        self._check_mode_flag_targets(node)
        self.generic_visit(node)

    def _check_mode_flag_targets(self, node: ast.AST) -> None:
        for target in _iter_assignment_targets(node):
            if not isinstance(target, ast.Attribute):
                continue
            if not isinstance(target.value, ast.Name) or target.value.id != "self":
                continue
            if target.attr in MODE_FLAG_PUBLIC_ATTRS:
                if self.current_function not in MODE_FLAG_MUTATOR_FUNCTIONS:
                    self.add(
                        target,
                        "R006",
                        "note mode flags must change through explicit transition helpers",
                    )
                continue
            if target.attr in MODE_FLAG_PRIVATE_ATTRS:
                if self.current_function not in MODE_FLAG_PRIVATE_MUTATOR_FUNCTIONS:
                    self.add(
                        target,
                        "R006",
                        "private note mode flag storage is initialization-only",
                    )

    def _check_mode_flag_setattr(self, node: ast.Call, chain: tuple[str, ...]) -> None:
        if chain not in {("setattr",), ("delattr",)}:
            return
        if len(node.args) < 2:
            return
        owner = node.args[0]
        attr_name = node.args[1]
        if not isinstance(owner, ast.Name) or owner.id != "self":
            return
        if not isinstance(attr_name, ast.Constant) or not isinstance(attr_name.value, str):
            return
        if attr_name.value in MODE_FLAG_PUBLIC_ATTRS:
            if self.current_function not in MODE_FLAG_MUTATOR_FUNCTIONS:
                self.add(
                    node,
                    "R006",
                    "note mode flags must change through explicit transition helpers",
                )
            return
        if attr_name.value in MODE_FLAG_PRIVATE_ATTRS:
            if self.current_function not in MODE_FLAG_PRIVATE_MUTATOR_FUNCTIONS:
                self.add(
                    node,
                    "R006",
                    "private note mode flag storage is initialization-only",
                )

    def _check_function_scope(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        has_text_delete, has_text_insert = _has_text_delete_insert_pair(node)
        if (
            has_text_delete
            and has_text_insert
            and node.name not in ALLOWED_DELETE_INSERT_FUNCTIONS
            and not _has_atomic_text_edit_pair(node)
        ):
            self.add(node, "R002", "paired self.text.delete/insert must use _replace_offsets or _atomic_text_edit")

        if node.name in TOGGLE_FUNCTIONS and _contains_wrapper_literal(node):
            self.add(node, "R004", "wrapper toggle methods must consume MARKDOWN_WRAPPERS instead of inline literals")

    def finish(self) -> None:
        allowed_count = GRANDFATHERED_TCLERROR_PASS_COUNTS.get(self.path.resolve(), 0)
        if len(self.tcl_error_pass_handlers) <= allowed_count:
            return
        for handler in self.tcl_error_pass_handlers[allowed_count:]:
            self.add(handler, "R005", "except tk.TclError: pass must route through _safe_tk or lower the grandfathered ceiling")


def check_path(path: Path) -> list[Violation]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    visitor = RuleVisitor(path)
    visitor.visit(tree)
    visitor.finish()
    return visitor.violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check Sticky Note Lite structural rules.")
    parser.add_argument("--paths", nargs="*", type=Path, default=list(DEFAULT_PATHS))
    args = parser.parse_args(argv)

    violations: list[Violation] = []
    for path in args.paths:
        violations.extend(check_path(path))

    if violations:
        for violation in violations:
            print(violation.format())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
