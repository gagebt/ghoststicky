import ast
import base64
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "sticky_notes.pyw"
MODULE_NAME = "sticky_notes_test_subject"


def load_sticky_notes_module():
    existing = sys.modules.get(MODULE_NAME)
    if existing is not None:
        return existing
    loader = importlib.machinery.SourceFileLoader(MODULE_NAME, str(MODULE_PATH))
    spec = importlib.util.spec_from_loader(MODULE_NAME, loader)
    if spec is None:
        raise RuntimeError(f"Unable to load spec for {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    loader.exec_module(module)
    return module


sticky_notes = load_sticky_notes_module()


def _no_op(*_args, **_kwargs):
    return None


# --- Blocking-dialog guard -------------------------------------------------
#
# The harness builds real Tk windows, so a dialog that nobody patched paints for
# real and then waits forever for a click that an unattended suite will never
# give it. These names are replaced for the whole module so that mistake fails
# loudly and immediately instead of hanging the run. Tests that mean to exercise
# a dialog patch over the guard as usual.
_BLOCKING_MESSAGEBOX_CALLS = (
    "showerror",
    "showwarning",
    "showinfo",
    "askyesno",
    "askyesnocancel",
    "askokcancel",
    "askretrycancel",
    "askquestion",
)
_BLOCKING_FILEDIALOG_CALLS = (
    "askopenfilename",
    "askopenfilenames",
    "asksaveasfilename",
    "askdirectory",
)
# Every banner the code asked for during the run, as (message,). The banner is
# recorded rather than built: constructing it would put a real window on the
# user's screen, and the project rule is that a suite raises no alerts at all.
# Tests assert on what was captured here, so the alarm path stays covered.
RECORDED_BANNERS = []
_dialog_guard_patchers = []


def _blocking_dialog_guard(module_name, call_name):
    def _refuse(*_args, **_kwargs):
        raise AssertionError(
            f"{module_name}.{call_name} was called without a patch. Blocking dialogs"
            " must not reach the test run; errors belong on the non-blocking path."
        )

    return _refuse


def _record_notification_banner(self, message):
    RECORDED_BANNERS.append(message)
    return None


def setUpModule():
    targets = [
        (sticky_notes.messagebox, "messagebox", _BLOCKING_MESSAGEBOX_CALLS),
        (sticky_notes.filedialog, "filedialog", _BLOCKING_FILEDIALOG_CALLS),
    ]
    for module, module_name, call_names in targets:
        for call_name in call_names:
            if not hasattr(module, call_name):
                continue
            patcher = patch.object(module, call_name, _blocking_dialog_guard(module_name, call_name))
            patcher.start()
            _dialog_guard_patchers.append(patcher)
    banner_patcher = patch.object(
        sticky_notes.StickyApp,
        "_build_notification_banner",
        _record_notification_banner,
    )
    banner_patcher.start()
    _dialog_guard_patchers.append(banner_patcher)


def tearDownModule():
    while _dialog_guard_patchers:
        _dialog_guard_patchers.pop().stop()


def _hex_to_rgb_components(value):
    value = str(value).strip().lstrip("#")
    if len(value) != 6:
        raise AssertionError(f"Expected #RRGGBB color, got {value!r}")
    return tuple(int(value[index : index + 2], 16) / 255.0 for index in (0, 2, 4))


def _linearized_color_component(value):
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def _relative_luminance(value):
    red, green, blue = _hex_to_rgb_components(value)
    return (
        0.2126 * _linearized_color_component(red)
        + 0.7152 * _linearized_color_component(green)
        + 0.0722 * _linearized_color_component(blue)
    )


def _contrast_ratio(foreground, background):
    foreground_luminance = _relative_luminance(foreground)
    background_luminance = _relative_luminance(background)
    lighter = max(foreground_luminance, background_luminance)
    darker = min(foreground_luminance, background_luminance)
    return (lighter + 0.05) / (darker + 0.05)


def _automation_safe_focus_set(widget):
    try:
        root = widget._root()
    except Exception:
        return None
    previous = getattr(root, "_test_focus_widget", None)
    if previous is widget:
        return None
    setattr(root, "_test_focus_widget", widget)
    previous_target = _focus_event_target(previous)
    current_target = _focus_event_target(widget)
    if previous_target is not None:
        if previous is not previous_target:
            try:
                previous.event_generate("<FocusOut>", when="tail")
            except Exception:
                pass
    if current_target is not None:
        if widget is not current_target:
            try:
                widget.event_generate("<FocusIn>", when="tail")
            except Exception:
                pass
    if previous_target is current_target:
        return None
    if previous_target is not None:
        try:
            previous_target.event_generate("<FocusOut>", when="tail")
        except Exception:
            pass
    if current_target is not None:
        try:
            current_target.event_generate("<FocusIn>", when="tail")
        except Exception:
            pass
    return None


def _automation_safe_focus_get(widget):
    try:
        root = widget._root()
    except Exception:
        return None
    return getattr(root, "_test_focus_widget", None)


def _focus_event_target(widget):
    if widget is None:
        return None
    try:
        return widget.winfo_toplevel()
    except Exception:
        return None


class StickyAppHarness:
    def __init__(self, module, *, resident=False, load_notes=_no_op):
        self.module = module
        self.resident = bool(resident)
        self._real_tk_factory = module.tk.Tk
        self._real_toplevel_factory = module.tk.Toplevel
        self.patchers = [
            patch.object(module.tk, "Tk", self._automation_safe_tk_factory),
            patch.object(module.tk, "Toplevel", self._automation_safe_toplevel_factory),
            patch.object(module.StickyApp, "_migrate_legacy_data_if_needed", _no_op),
            patch.object(module.StickyApp, "_load_notes", load_notes),
            patch.object(module.StickyApp, "save_now", _no_op),
            patch.object(module.StickyApp, "schedule_save", _no_op),
            patch.object(module.StickyNoteWindow, "_apply_os_window_traits", _no_op),
            patch.object(module, "desktop_shell_is_foreground", return_value=False),
            patch.object(module, "desktop_shell_covers_window", return_value=False),
            patch.object(module, "try_pin_window_to_all_desktops", return_value=False),
            patch.object(module.tk.Misc, "focus_set", _automation_safe_focus_set),
            patch.object(module.tk.Misc, "focus_force", _automation_safe_focus_set),
            patch.object(module.tk.Misc, "focus_get", _automation_safe_focus_get),
        ]
        self.app = None
        self.started_patchers = []

    def _automation_safe_tk_factory(self, *args, **kwargs):
        root = self._real_tk_factory(*args, **kwargs)
        root.withdraw()
        try:
            root.attributes("-alpha", 0.0)
        except Exception:
            pass
        return root

    def _automation_safe_toplevel_factory(self, *args, **kwargs):
        window = self._real_toplevel_factory(*args, **kwargs)
        try:
            window.withdraw()
            window.attributes("-alpha", 0.0)
            window.deiconify()
        except Exception:
            pass
        return window

    def _make_note_automation_safe(self, note):
        try:
            note.window.attributes("-alpha", 0.0)
        except Exception:
            pass
        try:
            note.window.attributes("-topmost", False)
        except Exception:
            pass

    def __enter__(self):
        self.module.reset_safe_tk_swallowed_errors()
        try:
            self._start_patchers()
            try:
                self.app = self.module.StickyApp(resident=self.resident)
            except self.module.tk.TclError as exc:
                if not self._is_transient_tk_library_error(exc):
                    raise
                self._stop_patchers()
                self.module.reset_safe_tk_swallowed_errors()
                self._start_patchers()
                self.app = self.module.StickyApp(resident=self.resident)
            self.app.root._test_focus_widget = None
            for note in tuple(self.app.notes.values()):
                self._make_note_automation_safe(note)
            self.app.root.update_idletasks()
            self.app.root.update()
            for attr_name in ("periodic_save_after_id", "minimize_guard_after_id"):
                after_id = getattr(self.app, attr_name)
                if after_id is not None:
                    self.app.root.after_cancel(after_id)
                    setattr(self.app, attr_name, None)
            return self.app
        except Exception:
            self._destroy_app()
            self._stop_patchers()
            raise

    @staticmethod
    def _is_transient_tk_library_error(exc):
        message = str(exc).lower()
        return (
            "can't find a usable" in message
            or "tcl_findlibrary" in message
            or "couldn't read file" in message
        )

    def _start_patchers(self):
        self.started_patchers = []
        for patcher in self.patchers:
            patcher.start()
            self.started_patchers.append(patcher)

    def _stop_patchers(self):
        for patcher in reversed(self.started_patchers):
            patcher.stop()
        self.started_patchers = []

    def _destroy_app(self):
        if self.app is None:
            return
        try:
            for note in tuple(self.app.notes.values()):
                for after_id in getattr(note, "_trait_after_ids", ()):
                    try:
                        note.window.after_cancel(after_id)
                    except Exception:
                        pass
                note._trait_after_ids.clear()
                getattr(note, "_trait_after_ids_by_key", {}).clear()
            self.app.root.update_idletasks()
            self.app.root.destroy()
        except Exception:
            pass
        self.app = None

    def __exit__(self, exc_type, exc, tb):
        self._destroy_app()
        self._stop_patchers()
        return False


class NoteEffectSnapshot:
    def __init__(self, note):
        self.text = note.text.get("1.0", "end-1c")
        self.selection = tuple(str(index) for index in note.text.tag_ranges("sel"))
        attachments_dir = getattr(note.app, "attachments_dir", None)
        if attachments_dir is not None and attachments_dir.exists():
            self.attachments = tuple(sorted(path.name for path in attachments_dir.iterdir()))
        else:
            self.attachments = ()


class NoteEffectLog:
    def __init__(self, note):
        self.note = note
        self.before = NoteEffectSnapshot(note)
        self.after: NoteEffectSnapshot | None = None

    def capture_after(self):
        self.after = NoteEffectSnapshot(self.note)
        return self.after

    def assert_no_new_attachments(self, testcase):
        if self.after is None:
            self.capture_after()
        testcase.assertEqual(self.after.attachments, self.before.attachments)

    def assert_undo_restores_text(self, testcase):
        self.note.text.edit_undo()
        self.note.window.update_idletasks()
        self.note.window.update()
        testcase.assertEqual(self.note.text.get("1.0", "end-1c"), self.before.text)


class NoteCommandPolicyTests(unittest.TestCase):
    def _context(self, **overrides):
        values = {
            "mode": sticky_notes.NoteMode.EDITOR,
            "can_edit_text": True,
            "can_undo": False,
            "can_redo": False,
            "can_reopen": False,
            "editor_has_selection": False,
            "preview_has_selection": False,
            "clipboard_has_pasteable_content": None,
        }
        values.update(overrides)
        return sticky_notes.NoteCommandContext(**values)

    def _decision(self, action, **context_overrides):
        return sticky_notes.NoteCommandPolicy.evaluate(action, self._context(**context_overrides))

    def test_preview_mode_policy_ignores_hidden_editor_selection(self):
        decision = self._decision(
            "copy",
            mode=sticky_notes.NoteMode.NONEDITING_PREVIEW,
            editor_has_selection=True,
            preview_has_selection=False,
        )
        self.assertFalse(decision.enabled)

        decision = self._decision(
            "cut",
            mode=sticky_notes.NoteMode.NONEDITING_PREVIEW,
            editor_has_selection=True,
            preview_has_selection=False,
        )
        self.assertFalse(decision.enabled)

        decision = self._decision(
            "copy",
            mode=sticky_notes.NoteMode.NONEDITING_PREVIEW,
            editor_has_selection=True,
            preview_has_selection=True,
        )
        self.assertTrue(decision.enabled)
        self.assertIs(decision.target, sticky_notes.CommandTarget.PREVIEW)
        self.assertFalse(decision.enter_editor)

    def test_editor_mode_policy_keeps_editor_selection_authoritative(self):
        decision = self._decision("copy", editor_has_selection=True, preview_has_selection=True)

        self.assertTrue(decision.enabled)
        self.assertIs(decision.target, sticky_notes.CommandTarget.EDITOR)
        self.assertTrue(decision.enter_editor)

    def test_select_all_policy_targets_visible_preview_in_preview_mode(self):
        decision = self._decision("select_all", mode=sticky_notes.NoteMode.NONEDITING_PREVIEW)

        self.assertTrue(decision.enabled)
        self.assertIs(decision.target, sticky_notes.CommandTarget.PREVIEW)
        self.assertFalse(decision.enter_editor)

    def test_paste_policy_separates_menu_enablement_from_runtime_clipboard_check(self):
        menu_decision = self._decision("paste", clipboard_has_pasteable_content=None)
        empty_clipboard_decision = self._decision("paste", clipboard_has_pasteable_content=False)
        pasteable_clipboard_decision = self._decision("paste", clipboard_has_pasteable_content=True)

        self.assertTrue(menu_decision.enabled)
        self.assertFalse(empty_clipboard_decision.enabled)
        self.assertTrue(pasteable_clipboard_decision.enabled)
        self.assertTrue(pasteable_clipboard_decision.enter_editor)

    def test_read_only_policy_allows_only_view_copy_select_all_and_close(self):
        context = self._context(
            mode=sticky_notes.NoteMode.NONEDITING_PREVIEW,
            read_only=True,
            can_undo=True,
            can_redo=True,
            can_reopen=True,
            editor_has_selection=True,
            preview_has_selection=True,
            clipboard_has_pasteable_content=True,
        )
        decisions = {
            spec.action: sticky_notes.NoteCommandPolicy.evaluate(spec.action, context)
            for spec in sticky_notes.NOTE_COMMAND_SPECS
        }

        self.assertTrue(decisions["copy"].enabled)
        self.assertIs(decisions["copy"].target, sticky_notes.CommandTarget.PREVIEW)
        self.assertTrue(decisions["select_all"].enabled)
        self.assertIs(decisions["select_all"].target, sticky_notes.CommandTarget.PREVIEW)
        self.assertTrue(decisions["close_note"].enabled)
        for action, decision in decisions.items():
            if action not in {"copy", "select_all", "close_note"}:
                self.assertFalse(decision.enabled, action)


class NoteViewStateTests(unittest.TestCase):
    def test_note_mode_uses_collapsed_first_then_visible_preview(self):
        collapsed = sticky_notes.NoteViewState(
            is_collapsed=True,
            controls_visible=False,
            passive_header_reopen_active=True,
            active_preview_mode_active=True,
            preview_visible=True,
            supports_nonediting_preview=True,
        )
        self.assertIs(collapsed.note_mode(), sticky_notes.NoteMode.COLLAPSED)

        preview = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=False,
            passive_header_reopen_active=False,
            active_preview_mode_active=True,
            preview_visible=True,
            supports_nonediting_preview=True,
        )
        self.assertIs(preview.note_mode(), sticky_notes.NoteMode.NONEDITING_PREVIEW)

        editor = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=True,
            passive_header_reopen_active=False,
            active_preview_mode_active=True,
            preview_visible=True,
            supports_nonediting_preview=True,
        )
        self.assertIs(editor.note_mode(), sticky_notes.NoteMode.EDITOR)

    def test_nonediting_preview_policy_separates_active_support_from_passive_reopen(self):
        active_supported = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=True,
            passive_header_reopen_active=False,
            active_preview_mode_active=True,
            supports_nonediting_preview=True,
        )
        self.assertTrue(active_supported.should_show_nonediting_preview())

        active_unsupported = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=True,
            passive_header_reopen_active=False,
            active_preview_mode_active=True,
            supports_nonediting_preview=False,
        )
        self.assertFalse(active_unsupported.should_show_nonediting_preview())

        passive_plain = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=False,
            passive_header_reopen_active=True,
            active_preview_mode_active=False,
            supports_nonediting_preview=False,
            has_legacy_text_formatting=False,
        )
        self.assertTrue(passive_plain.should_show_nonediting_preview())

        passive_legacy = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=False,
            passive_header_reopen_active=True,
            active_preview_mode_active=False,
            supports_nonediting_preview=True,
            has_legacy_text_formatting=True,
        )
        self.assertFalse(passive_legacy.should_show_nonediting_preview())

    def test_editor_reentry_and_focus_repair_use_one_intent_model(self):
        normal_editor = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=True,
            passive_header_reopen_active=False,
            active_preview_mode_active=False,
            preview_visible=False,
        )
        self.assertFalse(normal_editor.has_nonediting_preview_intent())
        self.assertFalse(normal_editor.has_explicit_nonediting_preview_intent())
        self.assertFalse(normal_editor.needs_editor_reentry())
        self.assertFalse(normal_editor.should_force_nonediting_controls_hidden())

        hidden_controls = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=False,
            passive_header_reopen_active=False,
            active_preview_mode_active=False,
            preview_visible=False,
        )
        self.assertTrue(hidden_controls.has_nonediting_preview_intent())
        self.assertFalse(hidden_controls.has_explicit_nonediting_preview_intent())
        self.assertTrue(hidden_controls.needs_editor_reentry())

        stale_active_preview_with_controls = sticky_notes.NoteViewState(
            is_collapsed=False,
            controls_visible=True,
            passive_header_reopen_active=False,
            active_preview_mode_active=True,
            preview_visible=False,
        )
        self.assertTrue(stale_active_preview_with_controls.has_nonediting_preview_intent())
        self.assertTrue(stale_active_preview_with_controls.has_explicit_nonediting_preview_intent())
        self.assertTrue(stale_active_preview_with_controls.needs_editor_reentry())
        self.assertTrue(stale_active_preview_with_controls.should_force_nonediting_controls_hidden())


class SelectionIntentTests(unittest.TestCase):
    def test_selection_intent_uses_insert_edge_when_available(self):
        forward_selection = sticky_notes.SelectionIntent(
            start_offset=6,
            end_offset=10,
            insert_offset=10,
            anchor_offset=6,
        )
        reverse_selection = sticky_notes.SelectionIntent(
            start_offset=6,
            end_offset=10,
            insert_offset=6,
            anchor_offset=10,
        )

        self.assertEqual(forward_selection.active_edge_offset(direction=-1), 10)
        self.assertEqual(forward_selection.active_edge_offset(direction=1), 10)
        self.assertEqual(reverse_selection.active_edge_offset(direction=-1), 6)
        self.assertEqual(reverse_selection.active_edge_offset(direction=1), 6)

    def test_selection_intent_falls_back_to_anchor_then_direction(self):
        self.assertEqual(
            sticky_notes.SelectionIntent(
                start_offset=6,
                end_offset=10,
                insert_offset=8,
                anchor_offset=6,
            ).active_edge_offset(direction=1),
            10,
        )
        self.assertEqual(
            sticky_notes.SelectionIntent(
                start_offset=6,
                end_offset=10,
                insert_offset=8,
                anchor_offset=10,
            ).active_edge_offset(direction=-1),
            6,
        )
        direction_fallback = sticky_notes.SelectionIntent(
            start_offset=6,
            end_offset=10,
            insert_offset=8,
            anchor_offset=None,
        )
        self.assertEqual(direction_fallback.active_edge_offset(direction=-1), 6)
        self.assertEqual(direction_fallback.active_edge_offset(direction=1), 10)


class MarkdownPreviewProjectionTests(unittest.TestCase):
    def test_projection_blocks_preserve_blank_lines_before_list(self):
        blocks = sticky_notes.markdown_preview_projection_blocks("one\n\n\n- item")

        self.assertEqual(
            blocks,
            [
                sticky_notes.MarkdownPreviewBlock("one\n\n", leading_blank_lines=0, compact_before_list=True),
                sticky_notes.MarkdownPreviewBlock("- item", leading_blank_lines=1, compact_before_list=False),
            ],
        )

    def test_projection_blocks_keep_compact_no_blank_list_transition(self):
        blocks = sticky_notes.markdown_preview_projection_blocks("one\n- item")

        self.assertEqual(
            blocks,
            [
                sticky_notes.MarkdownPreviewBlock("one\n", leading_blank_lines=0, compact_before_list=True),
                sticky_notes.MarkdownPreviewBlock("- item", leading_blank_lines=0, compact_before_list=True),
            ],
        )

    def test_details_tail_gap_consumes_existing_details_separator(self):
        self.assertEqual(sticky_notes.consume_one_leading_markdown_gap("\n\nTail"), "Tail")
        self.assertEqual(sticky_notes.consume_one_leading_markdown_gap("\n\n\nTail"), "\nTail")


class MarkdownTableFormattingTests(unittest.TestCase):
    def test_plain_table_formatter_applies_column_alignment_markers(self):
        ast_nodes = sticky_notes.MARKDOWN_AST_PARSER(
            "| Left | Center | Right |\n"
            "| :--- | :---: | ---: |\n"
            "| x | y | z |\n"
        )
        table_node = ast_nodes[0]

        formatted = sticky_notes._format_markdown_table(table_node)

        self.assertEqual(
            formatted,
            "Left | Center | Right\n"
            "-----+--------+------\n"
            "x    |   y    |     z",
        )


class MarkdownInlineDestinationParsingTests(unittest.TestCase):
    def test_escaped_link_label_round_trips_through_inline_parser(self):
        label = r"foo]bar\baz"
        escaped = sticky_notes.escape_markdown_label(label)
        source = f"[{escaped}](https://example.com)"

        match = sticky_notes.MARKDOWN_INLINE_LINK_RE.search(source)

        self.assertIsNotNone(match)
        self.assertEqual(sticky_notes.unescape_markdown_label(match.group("label")), label)
        result = sticky_notes.find_surrounding_markdown_link_or_image_range(
            source,
            source.index(escaped),
            source.index(escaped) + len(escaped),
        )
        self.assertEqual(result, (0, len(source), label))

    def test_escaped_image_alt_round_trips_through_inline_parser(self):
        alt = r"plot]v1\final"
        escaped = sticky_notes.escape_markdown_label(alt)
        source = f"![{escaped}](attachments/plot.png)"

        match = sticky_notes.MARKDOWN_INLINE_IMAGE_RE.search(source)

        self.assertIsNotNone(match)
        self.assertEqual(sticky_notes.unescape_markdown_label(match.group("alt")), alt)
        result = sticky_notes.find_surrounding_markdown_link_or_image_range(
            source,
            source.index(escaped),
            source.index(escaped) + len(escaped),
        )
        self.assertEqual(result, (0, len(source), alt))

    def test_inline_link_destination_allows_one_balanced_parenthesis_pair(self):
        source = "See [Py](https://en.wikipedia.org/wiki/Python_(programming_language)) now"

        match = sticky_notes.MARKDOWN_INLINE_LINK_RE.search(source)

        self.assertIsNotNone(match)
        self.assertEqual(
            match.group("target"),
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
        )
        self.assertEqual(
            match.group(0),
            "[Py](https://en.wikipedia.org/wiki/Python_(programming_language))",
        )
        result = sticky_notes.find_surrounding_markdown_link_or_image_range(
            source,
            source.index("Py"),
            source.index("Py") + 2,
        )
        self.assertIsNotNone(result)
        self.assertEqual(source[result[0]:result[1]], match.group(0))

    def test_inline_image_destination_allows_one_balanced_parenthesis_pair(self):
        source = "![Plot](attachments/chart_(final).png)"

        match = sticky_notes.MARKDOWN_INLINE_IMAGE_RE.search(source)

        self.assertIsNotNone(match)
        self.assertEqual(match.group("source"), "attachments/chart_(final).png")
        self.assertEqual(match.group(0), source)


class HtmlClipboardFormattingTests(unittest.TestCase):
    @staticmethod
    def _cf_html_payload(fragment: str, *, before_fragment: str = "") -> bytes:
        body = (
            f"<html><body>{before_fragment}<!--StartFragment-->"
            f"{fragment}"
            "<!--EndFragment--></body></html>"
        )
        header_template = (
            "Version:0.9\r\n"
            "StartHTML:{start_html:010d}\r\n"
            "EndHTML:{end_html:010d}\r\n"
            "StartFragment:{start_fragment:010d}\r\n"
            "EndFragment:{end_fragment:010d}\r\n"
        )
        placeholder = header_template.format(start_html=0, end_html=0, start_fragment=0, end_fragment=0)
        start_html = len(placeholder.encode("utf-8"))
        body_bytes = body.encode("utf-8")
        before_marker = f"<html><body>{before_fragment}<!--StartFragment-->".encode("utf-8")
        fragment_bytes = fragment.encode("utf-8")
        start_fragment = start_html + len(before_marker)
        end_fragment = start_fragment + len(fragment_bytes)
        end_html = start_html + len(body_bytes)
        header = header_template.format(
            start_html=start_html,
            end_html=end_html,
            start_fragment=start_fragment,
            end_fragment=end_fragment,
        )
        return header.encode("utf-8") + body_bytes

    def test_extract_cf_html_fragment_uses_utf8_byte_offsets(self):
        payload = self._cf_html_payload(
            "<p><strong>Жирный</strong></p>",
            before_fragment="emoji 😀 before ",
        )

        fragment = sticky_notes.extract_windows_clipboard_html_fragment(payload)

        self.assertEqual(fragment, "<p><strong>Жирный</strong></p>")

    def test_html_clipboard_fragment_to_markdown_preserves_formatting_and_links(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            '<p><strong>Bold</strong> and <em>italic</em><br>'
            '<u>under</u> <s>gone</s> '
            '<a href="https://example.com/a b">link</a></p>'
        )

        self.assertEqual(
            markdown,
            "**Bold** and *italic*\n<u>under</u> ~~gone~~ [link](https://example.com/a%20b)",
        )

    def test_html_clipboard_fragment_to_markdown_escapes_text_node_markdown(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown("<p>price: 5 * 3 [x] #1</p>")

        self.assertEqual(markdown, r"price: 5 \* 3 \[x\] \#1")

    def test_html_clipboard_fragment_to_markdown_keeps_list_structure(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            "<ol start=\"2\"><li><strong>Second</strong></li><li>Third</li></ol>"
        )

        self.assertEqual(markdown, "2. **Second**\n3. Third")

    def test_html_clipboard_fragment_to_markdown_separates_list_blocks_from_plain_lines(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            "<p>Line A</p>"
            "<ul><li>Bullet 1</li></ul>"
            "<p>Line B</p>"
            "<p>Line C</p>"
            "<ul><li>Bullet 2</li></ul>"
            "<p>Line D</p>"
        )

        self.assertEqual(
            markdown,
            "Line A\n- Bullet 1\n\nLine B\nLine C\n- Bullet 2\n\nLine D",
        )

    def test_html_clipboard_fragment_to_markdown_keeps_intra_item_continuation_scoped(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            "<ul><li>Bullet 1<br>Continuation</li></ul><p>Plain after list</p>"
        )

        self.assertEqual(markdown, "- Bullet 1\n  Continuation\n\nPlain after list")

    def test_html_clipboard_fragment_to_markdown_uses_marker_width_for_ordered_continuations(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            '<ol start="10"><li>Tenth<br>Continuation</li></ol><p>Plain after list</p>'
        )

        self.assertEqual(markdown, "10. Tenth\n    Continuation\n\nPlain after list")

    def test_html_clipboard_fragment_to_markdown_keeps_nested_list_exit_scoped_to_parent_item(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            "<ul><li>Parent<ul><li>Child</li></ul>Done</li></ul><p>Plain after list</p>"
        )

        self.assertEqual(markdown, "- Parent\n  - Child\n  Done\n\nPlain after list")

    def test_html_clipboard_fragment_to_markdown_separates_blockquote_scope_from_following_plain_lines(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            "<blockquote><p>Quote</p><p>More</p></blockquote><p>Plain after quote</p>"
        )

        self.assertEqual(markdown, "> Quote\n> More\n\nPlain after quote")

    def test_html_clipboard_fragment_to_markdown_keeps_ordered_start_parseable_after_plain_block(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            '<p>Intro</p><ol start="2"><li>Second</li></ol><p>After</p>'
        )

        self.assertEqual(markdown, "Intro\n\n2. Second\n\nAfter")

    def test_html_clipboard_fragment_to_markdown_keeps_document_structure(self):
        markdown = sticky_notes.html_clipboard_fragment_to_markdown(
            "<h2>Title</h2>"
            "<blockquote><p>First line</p><p><em>Second</em> line</p></blockquote>"
            "<hr>"
            "<pre><code>x = 1\nprint(x)</code></pre>"
        )

        self.assertEqual(
            markdown,
            "## Title\n\n> First line\n> *Second* line\n\n---\n\n```\nx = 1\nprint(x)\n```",
        )


class StickyNoteStructuralTests(unittest.TestCase):
    def test_safe_tk_records_swallowed_errors_and_allows_explicit_escape_hatch(self):
        sticky_notes.reset_safe_tk_swallowed_errors()

        def raise_tcl_error():
            raise sticky_notes.tk.TclError("missing widget")

        self.assertEqual(sticky_notes._safe_tk(raise_tcl_error, default="fallback"), "fallback")
        self.assertEqual(len(sticky_notes.safe_tk_swallowed_errors()), 1)

        with sticky_notes.allow_swallowed_tk():
            self.assertIsNone(sticky_notes._safe_tk(raise_tcl_error))

        self.assertEqual(len(sticky_notes.safe_tk_swallowed_errors()), 1)
        self.assertEqual(len(sticky_notes.safe_tk_swallowed_errors(include_allowed=True)), 2)
        sticky_notes.reset_safe_tk_swallowed_errors()

    def test_note_mode_flags_change_only_through_transition_helpers(self):
        tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node

        mode_attrs = {
            "controls_visible",
            "passive_header_reopen_active",
            "active_preview_mode_active",
            "is_collapsed",
        }
        allowed_functions = {
            "__init__",
            "_clear_nonediting_preview_intent",
            "_enter_editor_intent",
            "_enter_nonediting_preview_intent",
            "_enter_collapsed_intent",
            "_enter_expanded_intent",
        }
        violations = []

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue

            for target in targets:
                if not (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                    and target.attr in mode_attrs
                ):
                    continue

                parent = node
                function_name = None
                class_name = None
                while parent in parents:
                    parent = parents[parent]
                    if function_name is None and isinstance(parent, ast.FunctionDef):
                        function_name = parent.name
                    if class_name is None and isinstance(parent, ast.ClassDef):
                        class_name = parent.name
                if class_name == "StickyNoteWindow" and function_name not in allowed_functions:
                    violations.append(f"{node.lineno}:{function_name}.{target.attr}")

        self.assertEqual([], violations)

    def test_markdown_wrappers_are_single_source_for_toggle_clear_render_and_shortcuts(self):
        wrapper_names = [spec.name for spec in sticky_notes.MARKDOWN_WRAPPERS]
        self.assertEqual(wrapper_names, ["bold", "italic", "underline", "strikethrough"])
        self.assertEqual(set(sticky_notes.MARKDOWN_WRAPPERS_BY_NAME), set(wrapper_names))

        clear_pairs = set(sticky_notes.markdown_clear_formatting_wrapper_pairs())
        command_specs = sticky_notes.NOTE_COMMANDS_BY_ACTION
        shortcut_specs = {
            spec.action: spec
            for spec in sticky_notes.CONTROL_SHORTCUT_SPECS
            if spec.action in wrapper_names
        }

        for spec in sticky_notes.MARKDOWN_WRAPPERS:
            with self.subTest(wrapper=spec.name):
                self.assertTrue(hasattr(sticky_notes.StickyNoteWindow, spec.toggle_callback_name))
                self.assertEqual(command_specs[spec.name].callback_name, spec.toggle_callback_name)
                self.assertEqual(command_specs[spec.name].hotkey_label, sticky_notes._control_hotkey_label(
                    spec.shortcut_keysym,
                    shift=spec.shortcut_shift,
                ))
                self.assertEqual(shortcut_specs[spec.name].shift, spec.shortcut_shift)
                self.assertEqual(shortcut_specs[spec.name].keysyms, (spec.shortcut_keysym.lower(),))
                self.assertEqual(
                    shortcut_specs[spec.name].keycodes,
                    (sticky_notes._shortcut_keycode(spec.shortcut_keysym),),
                )
                for pair in spec.wrapper_pairs:
                    self.assertIn(pair, clear_pairs)
                for tag in spec.html_open_tags:
                    self.assertIs(sticky_notes.MARKDOWN_WRAPPERS_BY_HTML_OPEN_TAG[tag], spec)
                for tag in spec.html_close_tags:
                    self.assertIs(sticky_notes.MARKDOWN_WRAPPERS_BY_HTML_CLOSE_TAG[tag], spec)
                if spec.ast_node_type is not None:
                    self.assertIs(sticky_notes.MARKDOWN_WRAPPERS_BY_AST_NODE[spec.ast_node_type], spec)

    def test_project_rule_checker_has_no_violations(self):
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "check_rules.py")],
            cwd=str(REPO_ROOT),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_project_rule_checker_rejects_deliberate_violations(self):
        bad_source = """
class Bad:
    def __init__(self):
        self.window = None
        self.text = None

    def bad_except(self):
        try:
            risky()
        except:
            pass

    def bad_tcl_pass(self):
        try:
            risky()
        except tk.TclError:
            pass

    def bad_after(self):
        self.window.after_idle(lambda: None)

    def _toggle_bold(self):
        self._toggle_markup_wrapper((("**", "**"),), default_prefix="**", default_suffix="**")

    def bad_text_pair(self):
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "x")

    def bad_mode_flag(self):
        self.controls_visible = True
        setattr(self, "passive_header_reopen_active", True)
        self._active_preview_mode_active = False

    def bad_blocking_error_dialog(self):
        messagebox.showerror("Broken", "something failed")
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_path = Path(tmp_dir) / "bad_rules.py"
            bad_path.write_text(bad_source, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(REPO_ROOT / "tools" / "check_rules.py"), "--paths", str(bad_path)],
                cwd=str(REPO_ROOT),
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        for code in ("R001", "R002", "R003", "R004", "R005", "R006", "R007"):
            with self.subTest(code=code):
                self.assertIn(code, result.stdout + result.stderr)

    def test_project_rule_checker_allows_only_the_deliberate_confirmation_dialog(self):
        # R007 has to distinguish a blocking error report from a deliberate
        # confirmation gate. Planting both shapes proves it separates them rather
        # than passing everything or failing everything.
        mixed_source = """
class Mixed:
    def prompt_restore_backup_copy(self):
        return messagebox.askyesno("Restore backup copy", "Replace the note set?")

    def prompt_something_else(self):
        return messagebox.askyesno("Other", "Blocking question in the wrong place")
"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            mixed_path = Path(tmp_dir) / "mixed_rules.py"
            mixed_path.write_text(mixed_source, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(REPO_ROOT / "tools" / "check_rules.py"), "--paths", str(mixed_path)],
                cwd=str(REPO_ROOT),
                text=True,
                capture_output=True,
                check=False,
            )

        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        r007_lines = [line for line in output.splitlines() if "R007" in line]
        self.assertEqual(len(r007_lines), 1, output)
        self.assertIn("askyesno", r007_lines[0])
        # The identical call is allowed on line 4 and rejected on line 7, which is
        # what proves the allowlist keys on the enclosing function and not on the
        # dialog name.
        self.assertIn(":7:", r007_lines[0])

    def test_app_source_has_no_blocking_error_dialogs(self):
        # A direct read of the shipped source, independent of the AST checker, so
        # the two gauges cannot fail the same way. Only the deliberate
        # confirmation may call into messagebox.
        tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"), filename=str(MODULE_PATH))
        offenders = []
        for parent in ast.walk(tree):
            if not isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(parent):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if not isinstance(func, ast.Attribute):
                    continue
                owner = func.value
                if isinstance(owner, ast.Name) and owner.id == "messagebox":
                    offenders.append((parent.name, func.attr))

        self.assertEqual(offenders, [("prompt_restore_backup_copy", "askyesno")])

    def test_docs_match_hidden_resize_zone_contract(self):
        spec_text = (REPO_ROOT / "SPEC.md").read_text(encoding="utf-8")
        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

        self.assertIn("hidden side and corner zones", spec_text.lower())
        self.assertIn("hidden edge and corner resize", readme_text.lower())
        self.assertNotIn("hidden side-edge resize", readme_text.lower())

    def test_gitignore_excludes_private_state_and_generated_artifacts(self):
        ignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")

        for pattern in (
            "notes*",
            "ghoststicky.log*",
            ".ghoststicky.instance.*",
            "daily-backups/",
            "attachments/",
            "recovery/",
            "*.png",
            ".coverage",
            "__pycache__/",
            "_sn_diag.py",
        ):
            with self.subTest(pattern=pattern):
                self.assertIn(pattern, ignore_text)

    def test_try_pin_window_to_all_desktops_verifies_pin_state(self):
        calls = []

        class FakeAppView:
            def __init__(self, *, hwnd):
                calls.append(("init", hwnd))

            def pin(self):
                calls.append(("pin",))

            def is_pinned(self):
                calls.append(("is_pinned",))
                return False

        with (
            patch.object(sticky_notes, "AppView", FakeAppView),
            patch.object(sticky_notes, "get_root_window", return_value=4321),
        ):
            self.assertFalse(sticky_notes.try_pin_window_to_all_desktops(1234))

        self.assertEqual(calls, [("init", 4321), ("pin",), ("is_pinned",)])

    def test_try_pin_window_to_all_desktops_returns_false_without_appview(self):
        with patch.object(sticky_notes, "AppView", None):
            self.assertFalse(sticky_notes.try_pin_window_to_all_desktops(1234))

    def test_inherited_dwm_cloak_is_shell_managed(self):
        self.assertTrue(sticky_notes.is_shell_managed_cloak(sticky_notes.DWM_CLOAKED_SHELL))
        self.assertTrue(sticky_notes.is_shell_managed_cloak(sticky_notes.DWM_CLOAKED_INHERITED))
        self.assertTrue(
            sticky_notes.is_shell_managed_cloak(
                sticky_notes.DWM_CLOAKED_SHELL | sticky_notes.DWM_CLOAKED_INHERITED
            )
        )
        self.assertFalse(sticky_notes.is_shell_managed_cloak(sticky_notes.DWM_CLOAKED_APP))

    def test_native_minimize_block_schedules_restore_and_delegates_other_messages(self):
        note = SimpleNamespace(
            app=SimpleNamespace(flush_pending_save=unittest.mock.Mock(return_value=True)),
            _native_wndproc=None,
            _native_prev_wndproc=None,
            _schedule_window_callback=unittest.mock.Mock(),
            ensure_visible=unittest.mock.Mock(),
        )

        with (
            patch.object(sticky_notes, "_get_window_long", return_value=98765),
            patch.object(sticky_notes, "_set_window_long") as set_window_long,
            patch.object(sticky_notes.user32, "CallWindowProcW", return_value=2468) as call_prev,
        ):
            sticky_notes.StickyNoteWindow._ensure_native_minimize_block(note, hwnd=4321)
            set_window_long.assert_called_once()

            self.assertEqual(
                note._native_wndproc(4321, sticky_notes.WM_SYSCOMMAND, sticky_notes.SC_MINIMIZE, 0),
                0,
            )
            note._schedule_window_callback.assert_called_once_with(
                0,
                note.ensure_visible,
                key="ensure_visible",
            )
            call_prev.assert_not_called()

            note._schedule_window_callback.reset_mock()
            self.assertEqual(
                note._native_wndproc(4321, sticky_notes.WM_SIZE, sticky_notes.SIZE_MINIMIZED, 0),
                0,
            )
            note._schedule_window_callback.assert_called_once_with(
                0,
                note.ensure_visible,
                key="ensure_visible",
            )
            call_prev.assert_not_called()

            self.assertEqual(note._native_wndproc(4321, 0x1234, 55, 66), 2468)
            call_prev.assert_called_once()

    def test_native_session_end_flushes_pending_save_and_allows_query(self):
        app = SimpleNamespace(flush_pending_save=unittest.mock.Mock(return_value=True))
        note = SimpleNamespace(
            app=app,
            _native_wndproc=None,
            _native_prev_wndproc=None,
            _schedule_window_callback=unittest.mock.Mock(),
            ensure_visible=unittest.mock.Mock(),
        )

        with (
            patch.object(sticky_notes, "_get_window_long", return_value=98765),
            patch.object(sticky_notes, "_set_window_long"),
            patch.object(sticky_notes.user32, "CallWindowProcW") as call_prev,
        ):
            sticky_notes.StickyNoteWindow._ensure_native_minimize_block(note, hwnd=4321)

            self.assertEqual(note._native_wndproc(4321, sticky_notes.WM_QUERYENDSESSION, 0, 0), 1)
            app.flush_pending_save.assert_called_once_with(reason="WM_QUERYENDSESSION")
            call_prev.assert_not_called()

            app.flush_pending_save.reset_mock()
            self.assertEqual(note._native_wndproc(4321, sticky_notes.WM_ENDSESSION, 1, 0), 0)
            app.flush_pending_save.assert_called_once_with(reason="WM_ENDSESSION")
            call_prev.assert_not_called()

    def test_apply_os_window_traits_does_not_prime_under_desktop_override_from_foreground_shell(self):
        note = SimpleNamespace(
            window=unittest.mock.Mock(winfo_id=unittest.mock.Mock(return_value=1234)),
            layer_mode="under",
            shell_cover_streak=0,
            desktop_override_active=True,
            desktop_override_streak=sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED,
            pinned_desktops=True,
            _ensure_native_minimize_block=unittest.mock.Mock(),
            _apply_window_layer=unittest.mock.Mock(),
            _refresh_header_text=unittest.mock.Mock(),
        )

        with (
            patch.object(sticky_notes, "get_root_window", return_value=4321),
            patch.object(sticky_notes, "apply_window_traits_base") as apply_traits,
            patch.object(sticky_notes.shell32, "DragAcceptFiles") as drag_accept,
            patch.object(sticky_notes, "set_dwm_bool_attribute"),
            patch.object(sticky_notes, "try_pin_window_to_all_desktops", return_value=False) as try_pin,
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
        ):
            sticky_notes.StickyNoteWindow._apply_os_window_traits(note)

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        apply_traits.assert_called_once_with(4321)
        self.assertEqual(int(drag_accept.call_args.args[0].value), 4321)
        try_pin.assert_called_once_with(4321)
        note._apply_window_layer.assert_called_once_with(save=False, hwnd=4321)
        note._refresh_header_text.assert_called_once_with()

    def test_apply_os_window_traits_leaves_visible_shell_cloaked_window_alone(self):
        note = SimpleNamespace(
            window=unittest.mock.Mock(winfo_id=unittest.mock.Mock(return_value=1234)),
            layer_mode="under",
            shell_cover_streak=sticky_notes.SHELL_COVER_STREAK_REQUIRED,
            desktop_override_active=True,
            desktop_override_streak=sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED,
            pinned_desktops=True,
            _ensure_native_minimize_block=unittest.mock.Mock(),
            _apply_window_layer=unittest.mock.Mock(),
            _refresh_header_text=unittest.mock.Mock(),
        )

        with (
            patch.object(sticky_notes, "get_root_window", return_value=4321),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=sticky_notes.DWM_CLOAKED_SHELL),
            patch.object(sticky_notes, "apply_window_traits_base") as apply_traits,
            patch.object(sticky_notes.shell32, "DragAcceptFiles") as drag_accept,
            patch.object(sticky_notes, "set_dwm_bool_attribute") as set_dwm,
            patch.object(sticky_notes, "try_pin_window_to_all_desktops") as try_pin,
        ):
            sticky_notes.StickyNoteWindow._apply_os_window_traits(note)

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        self.assertEqual(note.shell_cover_streak, 0)
        apply_traits.assert_not_called()
        drag_accept.assert_not_called()
        set_dwm.assert_not_called()
        try_pin.assert_not_called()
        note._apply_window_layer.assert_not_called()
        note._refresh_header_text.assert_called_once_with()


class StickyNoteUiTests(unittest.TestCase):
    def setUp(self):
        self.harness = StickyAppHarness(sticky_notes)
        self.app = self.harness.__enter__()
        self.note_a = next(iter(self.app.notes.values()))
        self._stabilize_note(self.note_a)
        self.note_a.window.geometry("+80+80")
        self.note_a.window.update_idletasks()
        self.note_b = self.app.create_note(x=460, y=80, width=sticky_notes.DEFAULT_WIDTH, body_height=sticky_notes.DEFAULT_BODY_HEIGHT)
        self.harness._make_note_automation_safe(self.note_b)
        self._stabilize_note(self.note_b)
        self.pump()

    def tearDown(self):
        try:
            self.assertEqual(sticky_notes.safe_tk_swallowed_errors(), [])
        finally:
            self.harness.__exit__(None, None, None)

    def pump(self, cycles=3):
        for _ in range(cycles):
            self.app.root.update_idletasks()
            self.app.root.update()

    def _stabilize_note(self, note):
        for after_id in list(getattr(note, "_trait_after_ids", ())):
            try:
                note.window.after_cancel(after_id)
            except Exception:
                pass
        note._trait_after_ids.clear()
        getattr(note, "_trait_after_ids_by_key", {}).clear()

    def _set_active_note_via_focus_events(self, note):
        target = note.window if note.is_collapsed else note.text
        target.focus_force()
        self.pump(6)

    def test_archived_preview_uses_real_read_only_renderer_and_closes_only_after_external_defocus(self):
        self._set_active_note_via_focus_events(self.note_b)
        archived = {
            "id": 901,
            "x": 160,
            "y": 160,
            "width": sticky_notes.DEFAULT_WIDTH,
            "body_height": sticky_notes.DEFAULT_BODY_HEIGHT,
            "text": "Plain archived note",
            "theme_id": 1,
            "layer_mode": "under",
            "collapsed": True,
            "closed": True,
        }
        self.app.closed_notes = [archived]
        original_archive = json.loads(json.dumps(self.app.closed_notes))
        original_note_ids = set(self.app.notes)
        original_next_id = self.app.next_id
        original_active_id = self.app.last_active_note_id

        with patch.object(self.app, "schedule_save") as schedule_save:
            preview = self.app.open_archived_note_preview(901)
            self.assertIsNotNone(preview)
            self.harness._make_note_automation_safe(preview)
            self._stabilize_note(preview)
            self.pump(6)

            self.assertIs(self.app.archived_note_preview, preview)
            self.assertNotIn(901, self.app.notes)
            self.assertEqual(preview.text.cget("state"), "disabled")
            self.assertEqual(preview.preview.winfo_manager(), "pack")
            self.assertFalse(preview.is_collapsed)
            self.assertEqual(preview.layer_mode, "over")
            self.assertTrue(self.app.focus_inside_any_note())
            with patch.object(preview, "_native_drop_files_and_point") as parse_drop:
                self.assertFalse(preview._handle_native_file_drop(123))
            parse_drop.assert_not_called()

            preview._on_focus_out(SimpleNamespace())
            preview.preview.focus_force()
            self.pump(6)
            self.assertIs(self.app.archived_note_preview, preview)

            self.note_b.text.focus_force()
            self.pump(6)

            self.assertIsNone(self.app.archived_note_preview)
            schedule_save.assert_not_called()

        self.assertEqual(self.app.closed_notes, original_archive)
        self.assertEqual(set(self.app.notes), original_note_ids)
        self.assertEqual(self.app.next_id, original_next_id)
        self.assertEqual(self.app.last_active_note_id, original_active_id)

    def test_new_note_creation_runs_immediate_and_deferred_visibility_repair(self):
        with patch.object(sticky_notes.StickyNoteWindow, "ensure_visible", autospec=True) as ensure_visible:
            note = self.app.create_note(
                x=520,
                y=120,
                width=sticky_notes.DEFAULT_WIDTH,
                body_height=sticky_notes.DEFAULT_BODY_HEIGHT,
            )
            self.harness._make_note_automation_safe(note)

            ensure_visible.assert_called_once_with(
                note,
                desktop_mode=False,
                allow_z_order_repair=False,
            )
            self.assertIn("post_create_visibility_repair", note._trait_after_ids_by_key)
            self.pump()

        self._stabilize_note(note)
        self.assertEqual(
            ensure_visible.call_args_list,
            [
                unittest.mock.call(note, desktop_mode=False, allow_z_order_repair=False),
                unittest.mock.call(note, desktop_mode=False, allow_z_order_repair=False),
            ],
        )

    def _focus_note_window_via_focus_events(self, note):
        note.window.focus_force()
        self.pump(6)

    def _reopen_collapsed_note_via_header_click(self, note):
        note.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        note.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump(6)

    def _prepare_markdown_preview_note(self, note, source="# Heading\n\nBody"):
        note.text.delete("1.0", "end")
        note.text.insert("1.0", source)
        self.pump()
        self._setup_only_enter_nonediting_preview(note)

    def _setup_only_mark_note_active(self, note):
        # State setup only. Do not use this helper for user-path focus/UX verification.
        self.app.mark_note_active(note.note_id)
        if not note.is_collapsed:
            note.controls_visible = True
            note._apply_visual_state(resize_window=False)
        self.pump()

    def _setup_only_focus_note_text(self, note):
        # State setup only. Do not use this helper for user-path focus/UX verification.
        self._setup_only_mark_note_active(note)
        note.text.focus_set()
        self.pump()

    def _setup_only_enter_nonediting_preview(self, note):
        # State setup only. Use for tests that intentionally construct rendered-preview mode.
        note.active_preview_mode_active = bool(
            not note.is_collapsed
            and note._supports_nonediting_preview_surface()
        )
        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

    def _reset_note_to_edit_mode(self, note, text_value="Editable body"):
        note.is_collapsed = False
        note.passive_header_reopen_active = False
        note.active_preview_mode_active = False
        note.controls_visible = True
        note.text.delete("1.0", "end")
        note.text.insert("1.0", text_value)
        note._apply_visual_state(resize_window=False)
        note.text.focus_force()
        self.pump(6)

    def _use_temp_app_dir(self, tmp_dir):
        self.app.app_dir = Path(tmp_dir)
        self.app.attachments_dir = self.app.app_dir / sticky_notes.ATTACHMENTS_DIR_NAME
        self.app.markdown_image_cache.clear()

    def _first_visible_preview_match(self, note, needle_values):
        for needle in needle_values:
            index = note.preview.search(needle, "1.0", stopindex="end")
            if not index:
                continue
            bbox = note.preview.bbox(index)
            if bbox is not None:
                return needle, index, bbox
        self.fail(f"No visible preview match found for {list(needle_values)!r}")

    def _preview_task_image_entries(self, note, status=None):
        image_name = None
        if status is not None:
            image_name = str(note._task_status_images[status])
        return [
            (value, index)
            for kind, value, index in note.preview.dump("1.0", "end", image=True)
            if kind == "image"
            and (
                image_name is None
                or value == image_name
                or str(value).startswith(f"{image_name}#")
            )
        ]

    def _first_visible_preview_task_image_bbox(self, note, status=None):
        for _image_name, index in self._preview_task_image_entries(note, status=status):
            bbox = note.preview.bbox(index)
            if bbox is not None:
                return index, bbox
        self.fail(f"No visible {status or ''} task image found")

    def _render_preview_text(self, note, source):
        note.text.delete("1.0", "end")
        note.text.insert("1.0", source)
        self.pump()
        self._setup_only_enter_nonediting_preview(note)
        return note.preview.get("1.0", "end-1c")

    def _preview_snippets_for_tag(self, note, tag_name):
        ranges = note.preview.tag_ranges(tag_name)
        return [
            note.preview.get(str(ranges[index]), str(ranges[index + 1]))
            for index in range(0, len(ranges), 2)
        ]

    def _assert_preview_structural_expectation(self, note, expected):
        if "text" in expected:
            self.assertEqual(note.preview.get("1.0", "end-1c"), expected["text"])
        for tag_name, snippets in expected.get("tag_snippets", {}).items():
            actual_snippets = self._preview_snippets_for_tag(note, tag_name)
            for snippet in snippets:
                with self.subTest(tag=tag_name, snippet=snippet):
                    self.assertTrue(
                        any(snippet in actual for actual in actual_snippets),
                        msg=f"{snippet!r} not found in {tag_name}: {actual_snippets!r}",
                    )
        for url, snippets in expected.get("link_targets", {}).items():
            matching_tags = [
                tag_name
                for tag_name, target in note._preview_link_targets.items()
                if target == url
            ]
            actual_snippets = []
            for tag_name in matching_tags:
                actual_snippets.extend(self._preview_snippets_for_tag(note, tag_name))
            for snippet in snippets:
                with self.subTest(url=url, snippet=snippet):
                    self.assertTrue(
                        any(snippet in actual for actual in actual_snippets),
                        msg=f"{snippet!r} not found in link {url}: {actual_snippets!r}",
                    )
        for url, title in expected.get("link_titles", {}).items():
            matching_titles = [
                note._preview_link_titles.get(tag_name)
                for tag_name, target in note._preview_link_targets.items()
                if target == url
            ]
            self.assertIn(title, matching_titles)
        if "task_target_count" in expected:
            self.assertEqual(len(note._preview_task_targets), expected["task_target_count"])
        if "details_section_count" in expected:
            self.assertEqual(len(note._preview_details_sections), expected["details_section_count"])
        if "image_count" in expected:
            image_entries = [entry for entry in note.preview.dump("1.0", "end", image=True) if entry[0] == "image"]
            self.assertEqual(len(image_entries), expected["image_count"])

    def _control_key_event(self, *, keysym, keycode, shift=False, widget=None, state=None):
        if state is None:
            state = 0x0001 if shift else 0
        return SimpleNamespace(keysym=keysym, keycode=keycode, state=state, widget=widget)

    def _icon_alpha_stats(self, image):
        alpha = image.getchannel("A")
        nonzero = [
            (index % image.width, index // image.width, value)
            for index, value in enumerate(alpha.getdata())
            if value
        ]
        self.assertTrue(nonzero)
        total_alpha = sum(value for _x, _y, value in nonzero)
        self.assertGreater(total_alpha, 0)
        unique_alpha = {value for _x, _y, value in nonzero}
        center_x = sum(x * value for x, _y, value in nonzero) / total_alpha
        center_y = sum(y * value for _x, y, value in nonzero) / total_alpha
        return unique_alpha, center_x, center_y

    def _icon_bbox(self, image):
        alpha = image.getchannel("A")
        nonzero = [
            (index % image.width, index // image.width)
            for index, value in enumerate(alpha.getdata())
            if value
        ]
        self.assertTrue(nonzero)
        xs = [x for x, _y in nonzero]
        ys = [y for _x, y in nonzero]
        return min(xs), max(xs), min(ys), max(ys)

    def _assert_pil_icon_has_visible_shape(self, image, name):
        self.assertIsNotNone(image, name)
        self.assertEqual(image.size, (sticky_notes.TITLE_BUTTON_ICON_WIDTH_PX, sticky_notes.TITLE_BUTTON_ICON_HEIGHT_PX))
        unique_alpha, center_x, center_y = self._icon_alpha_stats(image)
        left, right, top, bottom = self._icon_bbox(image)
        self.assertGreater(len(unique_alpha), 2, name)
        self.assertGreaterEqual(left, 0, name)
        self.assertLess(right, sticky_notes.TITLE_BUTTON_ICON_WIDTH_PX, name)
        self.assertGreaterEqual(top, 0, name)
        self.assertLess(bottom, sticky_notes.TITLE_BUTTON_ICON_HEIGHT_PX, name)
        self.assertGreater(center_x, 7, name)
        self.assertLess(center_x, 19, name)
        self.assertGreater(center_y, 5, name)
        self.assertLess(center_y, 17, name)

    def _assert_widget_rect_inside_window(self, note, widget):
        note.window.update_idletasks()
        window_left = int(note.window.winfo_rootx())
        window_top = int(note.window.winfo_rooty())
        window_right = window_left + int(note.window.winfo_width())
        window_bottom = window_top + int(note.window.winfo_height())
        widget_left = int(widget.winfo_rootx())
        widget_top = int(widget.winfo_rooty())
        widget_right = widget_left + int(widget.winfo_width())
        widget_bottom = widget_top + int(widget.winfo_height())
        self.assertGreaterEqual(widget_left, window_left)
        self.assertGreaterEqual(widget_top, window_top)
        self.assertLessEqual(widget_right, window_right)
        self.assertLessEqual(widget_bottom, window_bottom)

    def _assert_text_binding_routes_to(self, note, sequence, handler_name):
        self.assertIn(handler_name, note.text.bind(sequence))

    def test_first_non_empty_preview_line_uses_first_trimmed_non_empty_line(self):
        self.assertEqual(
            sticky_notes.first_non_empty_preview_line("\n \t \nSecond line\nThird line"),
            "Second line",
        )
        self.assertEqual(sticky_notes.first_non_empty_preview_line(" \n\t"), "")

    def test_first_non_empty_preview_line_strips_markdown_markup(self):
        self.assertEqual(
            sticky_notes.first_non_empty_preview_line("# Heading\n\nBody"),
            "Heading",
        )
        self.assertEqual(
            sticky_notes.first_non_empty_preview_line("![Logo](logo.png)\nBody"),
            "Logo",
        )

    def test_legacy_tag_spans_convert_to_markdown_text(self):
        converted = sticky_notes.legacy_tag_spans_to_markdown_text(
            "Hello world",
            {
                "fmt_b": [{"start": 0, "end": 5}],
                "fmt_u": [{"start": 6, "end": 11}],
            },
        )
        self.assertEqual(converted, "**Hello** <u>world</u>")

    def test_legacy_tag_spans_prefer_markdown_over_strong_em_markup(self):
        converted = sticky_notes.legacy_tag_spans_to_markdown_text(
            "Hello",
            {
                "fmt_bi": [{"start": 0, "end": 5}],
                "fmt_u": [{"start": 0, "end": 5}],
            },
        )
        self.assertEqual(converted, "***<u>Hello</u>***")

    def test_note_payload_migration_removes_tag_spans(self):
        payload = {
            "text": "Hello world",
            "tag_spans": {
                "fmt_b": [{"start": 0, "end": 5}],
            },
        }

        changed = sticky_notes.migrate_note_payload_to_markdown(payload)

        self.assertTrue(changed)
        self.assertEqual(payload["text"], "**Hello** world")
        self.assertNotIn("tag_spans", payload)

    def test_normalize_legacy_format_html_text_prefers_markdown_first_markup(self):
        normalized = sticky_notes.normalize_legacy_format_html_text(
            "<strong><em><u>Plan\n</u></em></strong>\nBody"
        )
        self.assertEqual(normalized, "***<u>Plan</u>***\n\nBody")

    def test_normalize_legacy_format_html_text_keeps_list_markers_outside_wrappers(self):
        normalized = sticky_notes.normalize_legacy_format_html_text(
            "<strong>Task\n- item one\n- item two</strong>\nAfter"
        )
        self.assertEqual(normalized, "**Task**\n- **item one**\n- **item two**\nAfter")

    def test_normalize_multiline_markdown_wrapper_keeps_list_markers_outside_wrappers(self):
        normalized = sticky_notes.normalize_legacy_format_html_text(
            "**Task\n- item one\n- item two**\nAfter"
        )
        self.assertEqual(normalized, "**Task**\n- **item one**\n- **item two**\nAfter")

    def test_normalize_multiline_markdown_wrapper_after_triple_star_block(self):
        normalized = sticky_notes.normalize_legacy_format_html_text(
            "***<u>Plan</u>***\n\nWalk\n\n**Task\n- item one\n- item two**\nAfter"
        )
        self.assertEqual(
            normalized,
            "***<u>Plan</u>***\n\nWalk\n\n**Task**\n- **item one**\n- **item two**\nAfter",
        )

    def test_normalize_multiline_markdown_wrapper_keeps_heading_and_quote_prefixes_outside_wrappers(self):
        normalized = sticky_notes.normalize_legacy_format_html_text(
            "**Task\n# Heading\n> quoted**\nAfter"
        )
        self.assertEqual(normalized, "**Task**\n# **Heading**\n> **quoted**\nAfter")

    def test_split_markdown_preview_segments_extracts_collapsible_sections(self):
        segments = sticky_notes.split_markdown_preview_segments(
            "Intro\n\n<details open>\n<summary>Plan</summary>\n\nBody\n</details>\n\nOutro"
        )

        self.assertEqual([segment.kind for segment in segments], ["markdown", "details", "markdown"])
        self.assertEqual(segments[1].summary_text, "Plan")
        self.assertEqual(segments[1].body_text, "Body\n")
        self.assertTrue(segments[1].default_open)

    def test_collapsed_header_preview_uses_first_non_empty_line(self):
        note = self.note_a
        note.window.geometry("420x240+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "\n   \nTitle line\nBody line")
        note.is_collapsed = True
        note.controls_visible = False
        note._apply_visual_state(resize_window=True)
        self.pump()
        self.assertEqual(note.title.cget("text"), "Title line")

    def test_collapsed_header_preview_uses_markdown_plain_text(self):
        note = self.note_a
        note.window.geometry("420x240+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Rendered title\n\nBody line")
        note.is_collapsed = True
        note.controls_visible = False
        note._apply_visual_state(resize_window=True)
        self.pump()
        self.assertEqual(note.title.cget("text"), "Rendered title")

    def test_collapsed_header_preview_separates_details_summary_from_body(self):
        # Without a break after <summary>, plain-text extraction smushed
        # "Sum" and the body into "Sumbody" for the collapsed-note title.
        note = self.note_a
        note.window.geometry("420x240+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details><summary>Visible summary</summary>hidden body</details>")
        note.is_collapsed = True
        note.controls_visible = False
        note._apply_visual_state(resize_window=True)
        self.pump()
        self.assertEqual(note.title.cget("text"), "Visible summary")

    def test_clicking_inactive_expanded_header_enters_editor_on_release(self):
        self._set_active_note_via_focus_events(self.note_a)
        self.note_b.controls_visible = False
        self.note_b.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertFalse(self.note_b.is_collapsed)
        self.note_b.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump(6)
        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_b.text)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertTrue(self.note_b.controls_visible)

    def test_single_clicking_active_header_collapses_note(self):
        self._set_active_note_via_focus_events(self.note_b)
        self.assertFalse(self.note_b.is_collapsed)
        self.note_b.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self.note_b.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump()
        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertTrue(self.note_b.is_collapsed)

    def test_active_header_collapse_moves_focus_off_hidden_editor(self):
        self._set_active_note_via_focus_events(self.note_b)
        self.assertIs(self.app.root.focus_get(), self.note_b.text)

        self.note_b.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self.note_b.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump(6)

        self.assertTrue(self.note_b.is_collapsed)
        self.assertFalse(self.note_b.text.winfo_manager())
        self.assertIs(self.app.root.focus_get(), self.note_b.window)
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_hotkey_collapse_moves_focus_off_hidden_editor(self):
        note = self.note_b
        self._set_active_note_via_focus_events(note)
        self.assertIs(self.app.root.focus_get(), note.text)

        result = note._hotkey_toggle_collapsed(None)
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertTrue(note.is_collapsed)
        self.assertFalse(note.text.winfo_manager())
        self.assertIs(self.app.root.focus_get(), note.window)
        self.assertIsNone(note._text_focus_after_id)
        self.assertIsNone(note._text_focus_after_mode)

    def test_global_new_note_from_collapsed_active_note_opens_expanded_editor(self):
        source = self.note_a
        self._set_active_note_via_focus_events(source)
        source.body_height = 188
        source.layer_mode = "under"
        source.toggle_collapsed()
        self.pump(6)
        self.assertTrue(source.is_collapsed)
        before_ids = set(self.app.notes)

        result = self.app._global_new_note(SimpleNamespace())
        self.pump(6)

        created_ids = set(self.app.notes) - before_ids
        self.assertEqual(result, "break")
        self.assertEqual(len(created_ids), 1)
        created = self.app.notes[created_ids.pop()]
        self.assertFalse(created.is_collapsed)
        self.assertEqual(created.body_height, source.body_height)
        self.assertEqual(created.layer_mode, source.layer_mode)
        self.assertEqual(self.app.last_active_note_id, created.note_id)
        self.assertIs(self.app.root.focus_get(), created.text)

    def test_explicit_create_note_collapsed_state_is_preserved(self):
        created = self.app.create_note(inherit_from=self.note_a, is_collapsed=True)
        self.pump(6)

        self.assertTrue(created.is_collapsed)
        self.assertFalse(created.text.winfo_manager())
        self.assertEqual(self.app.last_active_note_id, created.note_id)
        self.assertIs(self.app.root.focus_get(), created.window)

    def test_unarmed_header_release_does_not_collapse_or_save(self):
        self._set_active_note_via_focus_events(self.note_b)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertIsNone(self.note_b.drag_origin)

        with patch.object(self.note_b.app, "schedule_save") as schedule_save:
            self.note_b.header.event_generate("<ButtonRelease-1>", x=10, y=8)
            self.pump(6)

        self.assertFalse(self.note_b.is_collapsed)
        self.assertIsNone(self.note_b.drag_origin)
        self.assertFalse(self.note_b.drag_moved)
        self.assertFalse(self.note_b.pending_header_click_activation)
        schedule_save.assert_not_called()

    def test_active_preview_header_press_does_not_enter_editor_before_collapse(self):
        note = self.note_b
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        self.assertFalse(note.is_collapsed)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

        note.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()

        self.assertFalse(note.is_collapsed)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

        note.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump(6)

        self.assertTrue(note.is_collapsed)
        self.assertFalse(note.controls_visible)
        self.assertFalse(note.active_preview_mode_active)
        self.assertFalse(note.passive_header_reopen_active)

    def test_dragging_active_header_does_not_collapse_note(self):
        self._set_active_note_via_focus_events(self.note_b)
        start_pos = (self.note_b.window.winfo_x(), self.note_b.window.winfo_y())
        self.note_b.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self.note_b.header.event_generate("<B1-Motion>", x=60, y=34)
        self.pump()
        self.note_b.header.event_generate("<ButtonRelease-1>", x=60, y=34)
        self.pump()
        end_pos = (self.note_b.window.winfo_x(), self.note_b.window.winfo_y())
        self.assertFalse(self.note_b.is_collapsed)
        self.assertNotEqual(end_pos, start_pos)

    def test_active_preview_header_drag_keeps_preview_mode_and_does_not_collapse(self):
        note = self.note_b
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        start_pos = (note.window.winfo_x(), note.window.winfo_y())

        note.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        note.header.event_generate("<B1-Motion>", x=60, y=34)
        self.pump()
        note.header.event_generate("<ButtonRelease-1>", x=60, y=34)
        self.pump(6)

        end_pos = (note.window.winfo_x(), note.window.winfo_y())
        self.assertNotEqual(end_pos, start_pos)
        self.assertFalse(note.is_collapsed)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

    def test_dragging_inactive_header_does_not_activate_note(self):
        self._set_active_note_via_focus_events(self.note_a)
        self.note_b.controls_visible = False
        start_pos = (self.note_b.window.winfo_x(), self.note_b.window.winfo_y())
        self.note_b.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self._focus_note_window_via_focus_events(self.note_b)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.note_b.header.event_generate("<B1-Motion>", x=60, y=34)
        self.pump()
        self.note_b.header.event_generate("<ButtonRelease-1>", x=60, y=34)
        self.pump()
        end_pos = (self.note_b.window.winfo_x(), self.note_b.window.winfo_y())
        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertFalse(self.note_b.controls_visible)
        self.assertNotEqual(end_pos, start_pos)

    def test_first_body_click_after_desktop_restore_reactivates_same_note_without_collapsing(self):
        self._prepare_markdown_preview_note(self.note_a)
        self._set_active_note_via_focus_events(self.note_a)
        with (
            patch.object(self.note_a, "ensure_visible"),
            patch.object(self.note_b, "ensure_visible"),
            patch.object(self.note_a, "_window_needs_desktop_restore", return_value=True),
            patch.object(self.note_b, "_window_needs_desktop_restore", return_value=True),
        ):
            self.note_a._on_window_unmap(SimpleNamespace())
            self.note_b._on_window_unmap(SimpleNamespace())
            self.pump(6)

        self.app.root.focus_set()
        self.pump(6)

        self.assertTrue(self.app.note_reactivation_pending)
        self.assertFalse(self.note_a.controls_visible)
        self.assertEqual(self.note_a.preview.winfo_manager(), "pack")

        self.note_a.preview.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.app.note_reactivation_pending)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)

    def test_first_body_click_after_desktop_restore_reactivates_other_note_without_collapsing(self):
        self._prepare_markdown_preview_note(self.note_b)
        self._set_active_note_via_focus_events(self.note_a)
        with (
            patch.object(self.note_a, "ensure_visible"),
            patch.object(self.note_b, "ensure_visible"),
            patch.object(self.note_a, "_window_needs_desktop_restore", return_value=True),
            patch.object(self.note_b, "_window_needs_desktop_restore", return_value=True),
        ):
            self.note_a._on_window_unmap(SimpleNamespace())
            self.note_b._on_window_unmap(SimpleNamespace())
            self.pump(6)

        self.app.root.focus_set()
        self.pump(6)

        self.assertTrue(self.app.note_reactivation_pending)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")

        self.note_b.preview.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertTrue(self.note_b.controls_visible)
        self.assertFalse(self.app.note_reactivation_pending)
        self.assertIs(self.app.root.focus_get(), self.note_b.text)

    def test_first_header_click_after_desktop_restore_reactivates_expanded_note_without_collapsing(self):
        self._set_active_note_via_focus_events(self.note_a)
        with (
            patch.object(self.note_a, "ensure_visible"),
            patch.object(self.note_b, "ensure_visible"),
            patch.object(self.note_a, "_window_needs_desktop_restore", return_value=True),
            patch.object(self.note_b, "_window_needs_desktop_restore", return_value=True),
        ):
            self.note_a._on_window_unmap(SimpleNamespace())
            self.note_b._on_window_unmap(SimpleNamespace())
            self.pump(6)

        self.app.root.focus_set()
        self.pump(6)

        self.assertTrue(self.app.note_reactivation_pending)
        self.assertFalse(self.note_a.controls_visible)

        self.note_a.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self.note_a.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.app.note_reactivation_pending)
        self.assertIs(self.app.root.focus_get(), self.note_a.window)

    def test_first_header_click_after_desktop_restore_keeps_collapsed_note_collapsed(self):
        self._set_active_note_via_focus_events(self.note_a)
        self.note_a.toggle_collapsed()
        self.pump()
        with (
            patch.object(self.note_a, "ensure_visible"),
            patch.object(self.note_b, "ensure_visible"),
            patch.object(self.note_a, "_window_needs_desktop_restore", return_value=True),
            patch.object(self.note_b, "_window_needs_desktop_restore", return_value=True),
        ):
            self.note_a._on_window_unmap(SimpleNamespace())
            self.note_b._on_window_unmap(SimpleNamespace())
            self.pump(6)

        self.app.root.focus_set()
        self.pump(6)

        self.assertTrue(self.app.note_reactivation_pending)
        self.assertTrue(self.note_a.is_collapsed)

        self.note_a.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.pump()
        self.note_a.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertTrue(self.note_a.is_collapsed)
        self.assertFalse(self.note_a.controls_visible)
        self.assertFalse(self.app.note_reactivation_pending)
        self.assertIs(self.app.root.focus_get(), self.note_a.window)

    def test_focus_event_scheduling_coalesces_transient_sync_callbacks(self):
        note = self.note_b
        with (
            patch.object(note.window, "after_idle", side_effect=["after#1", "after#2"]) as after_idle_mock,
            patch.object(note.window, "after_cancel") as after_cancel_mock,
        ):
            note._on_focus_in(SimpleNamespace())
            self.assertEqual(note._focus_sync_after_id, "after#1")

            note._on_focus_out(SimpleNamespace())

        after_idle_mock.assert_has_calls(
            [
                unittest.mock.call(note._run_scheduled_focus_sync),
                unittest.mock.call(note._run_scheduled_focus_sync),
            ]
        )
        after_cancel_mock.assert_called_once_with("after#1")
        self.assertEqual(note._focus_sync_after_id, "after#2")

    def test_text_focus_scheduling_coalesces_transient_callbacks(self):
        note = self.note_b
        with (
            patch.object(note.window, "after_idle", side_effect=["after#1", "after#2"]) as after_idle_mock,
            patch.object(note.window, "after_cancel") as after_cancel_mock,
        ):
            note._schedule_text_focus_force()
            self.assertEqual(note._text_focus_after_id, "after#1")

            note._schedule_text_focus_force()

        after_idle_mock.assert_has_calls(
            [
                unittest.mock.call(note._run_scheduled_text_focus),
                unittest.mock.call(note._run_scheduled_text_focus),
            ]
        )
        after_cancel_mock.assert_called_once_with("after#1")
        self.assertEqual(note._text_focus_after_id, "after#2")
        self.assertEqual(note._text_focus_after_mode, "force")

    def test_text_focus_if_needed_scheduling_coalesces_transient_callbacks(self):
        note = self.note_b
        with (
            patch.object(note.window, "after_idle", side_effect=["after#1", "after#2"]) as after_idle_mock,
            patch.object(note.window, "after_cancel") as after_cancel_mock,
        ):
            note._schedule_text_focus_if_needed()
            self.assertEqual(note._text_focus_after_id, "after#1")

            note._schedule_text_focus_if_needed()

        after_idle_mock.assert_has_calls(
            [
                unittest.mock.call(note._run_scheduled_text_focus),
                unittest.mock.call(note._run_scheduled_text_focus),
            ]
        )
        after_cancel_mock.assert_called_once_with("after#1")
        self.assertEqual(note._text_focus_after_id, "after#2")
        self.assertEqual(note._text_focus_after_mode, "if_needed")

    def test_text_focus_scheduling_does_not_downgrade_force_to_if_needed(self):
        note = self.note_b
        with (
            patch.object(note.window, "after_idle", return_value="after#1") as after_idle_mock,
            patch.object(note.window, "after_cancel") as after_cancel_mock,
        ):
            note._schedule_text_focus_force()
            note._schedule_text_focus_if_needed()

        after_idle_mock.assert_called_once_with(note._run_scheduled_text_focus)
        after_cancel_mock.assert_not_called()
        self.assertEqual(note._text_focus_after_id, "after#1")
        self.assertEqual(note._text_focus_after_mode, "force")

    def test_window_callback_scheduling_tracks_and_removes_after_id(self):
        note = self.note_b
        callback = unittest.mock.Mock()

        with patch.object(note.window, "after", return_value="after#1") as after_mock:
            after_id = note._schedule_window_callback(0, callback)

        self.assertEqual(after_id, "after#1")
        self.assertIn("after#1", note._trait_after_ids)
        after_mock.assert_called_once()

        note._run_scheduled_window_callback(callback, "after#1")

        callback.assert_called_once_with()
        self.assertNotIn("after#1", note._trait_after_ids)

    def test_idle_window_callback_scheduling_tracks_and_removes_after_id(self):
        note = self.note_b
        callback = unittest.mock.Mock()

        with patch.object(note.window, "after_idle", return_value="after#1") as after_idle_mock:
            after_id = note._schedule_idle_window_callback(callback)

        self.assertEqual(after_id, "after#1")
        self.assertIn("after#1", note._trait_after_ids)
        after_idle_mock.assert_called_once()

        note._run_scheduled_window_callback(callback, "after#1")

        callback.assert_called_once_with()
        self.assertNotIn("after#1", note._trait_after_ids)

    def test_named_window_callback_scheduling_coalesces_transient_callbacks(self):
        note = self.note_b
        callback = unittest.mock.Mock()

        with (
            patch.object(note.window, "after", side_effect=["after#1", "after#2"]) as after_mock,
            patch.object(note.window, "after_cancel") as after_cancel_mock,
        ):
            note._schedule_window_callback(0, callback, key="ensure_visible")
            note._schedule_window_callback(0, callback, key="ensure_visible")

        after_mock.assert_has_calls(
            [
                unittest.mock.call(0, unittest.mock.ANY),
                unittest.mock.call(0, unittest.mock.ANY),
            ]
        )
        after_cancel_mock.assert_called_once_with("after#1")
        self.assertEqual(note._trait_after_ids, ["after#2"])
        self.assertEqual(note._trait_after_ids_by_key["ensure_visible"], "after#2")

    def test_named_idle_window_callback_scheduling_coalesces_transient_callbacks(self):
        note = self.note_b
        callback = unittest.mock.Mock()

        with (
            patch.object(note.window, "after_idle", side_effect=["after#1", "after#2"]) as after_idle_mock,
            patch.object(note.window, "after_cancel") as after_cancel_mock,
        ):
            note._schedule_idle_window_callback(callback, key="desktop_override_lift")
            note._schedule_idle_window_callback(callback, key="desktop_override_lift")

        after_idle_mock.assert_has_calls(
            [
                unittest.mock.call(unittest.mock.ANY),
                unittest.mock.call(unittest.mock.ANY),
            ]
        )
        after_cancel_mock.assert_called_once_with("after#1")
        self.assertEqual(note._trait_after_ids, ["after#2"])
        self.assertEqual(note._trait_after_ids_by_key["desktop_override_lift"], "after#2")

    def test_expand_from_header_click_routes_followup_focus_through_tracked_idle_callback(self):
        note = self.note_b
        with (
            patch.object(note, "toggle_collapsed") as toggle_collapsed_mock,
            patch.object(note, "_focus_window_for_passive_reopen") as focus_mock,
            patch.object(note, "_schedule_idle_window_callback") as schedule_idle_mock,
            patch.object(note.window, "after_idle") as raw_after_idle_mock,
        ):
            note._expand_from_header_click()

        toggle_collapsed_mock.assert_called_once_with(
            focus_editor_on_expand=False,
            show_controls_on_expand=False,
        )
        focus_mock.assert_called_once_with()
        schedule_idle_mock.assert_called_once_with(
            focus_mock,
            key="passive_reopen_focus",
        )
        raw_after_idle_mock.assert_not_called()

    def test_text_focus_if_needed_skips_note_that_is_no_longer_active(self):
        self.note_a.window.focus_force()
        self.pump(3)

        self.app.mark_note_active(self.note_b.note_id)
        self.note_a._schedule_text_focus_if_needed()
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.window)
        self.assertIsNot(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_text_focus_scheduler_preserves_force_when_weaker_mode_is_queued_afterward(self):
        self.app.root._test_focus_widget = self.app.root
        self.app.mark_note_active(self.note_a.note_id)

        self.note_a._schedule_text_focus_force()
        self.note_a._schedule_text_focus_if_needed()
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)

    def test_hide_controls_cancels_pending_text_focus(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)

        note._schedule_text_focus_if_needed()
        self.assertIsNotNone(note._text_focus_after_id)

        note.hide_controls()

        self.assertIsNone(note._text_focus_after_id)
        self.assertIsNone(note._text_focus_after_mode)

    def test_mark_note_active_cancels_pending_focus_work_on_previous_note(self):
        self._set_active_note_via_focus_events(self.note_a)
        self.note_a._schedule_focus_sync()
        self.note_a._schedule_text_focus_force()

        self.app.mark_note_active(self.note_b.note_id)

        self.assertIsNone(self.note_a._focus_sync_after_id)
        self.assertIsNone(self.note_a._text_focus_after_id)
        self.assertIsNone(self.note_a._text_focus_after_mode)
        self.assertFalse(self.note_a.controls_visible)

    def test_window_unmap_scheduling_coalesces_ensure_visible_callbacks(self):
        note = self.note_b
        with (
            patch.object(note, "_window_needs_desktop_restore", return_value=True),
            patch.object(note, "ensure_visible") as ensure_visible_mock,
        ):
            note._on_window_unmap(SimpleNamespace())
            note._on_window_unmap(SimpleNamespace())
            self.pump(6)

        ensure_visible_mock.assert_called_once_with()

    def test_window_unmap_arms_note_reactivation_before_visibility_restore(self):
        note = self.note_b
        self.assertFalse(self.app.note_reactivation_pending)

        with (
            patch.object(note, "_window_needs_desktop_restore", return_value=True),
            patch.object(note, "ensure_visible") as ensure_visible_mock,
        ):
            note._on_window_unmap(SimpleNamespace())
            self.pump(6)

        ensure_visible_mock.assert_called_once_with()
        self.assertTrue(self.app.note_reactivation_pending)

    def test_window_unmap_ignores_non_restore_unmaps(self):
        note = self.note_b
        self.assertFalse(self.app.note_reactivation_pending)

        with (
            patch.object(note, "_window_needs_desktop_restore", return_value=False),
            patch.object(note, "ensure_visible") as ensure_visible_mock,
        ):
            note._on_window_unmap(SimpleNamespace())
            self.pump(6)

        ensure_visible_mock.assert_not_called()
        self.assertFalse(self.app.note_reactivation_pending)

    def test_window_unmap_ignores_visible_shell_cloaked_virtual_desktop_window(self):
        note = self.note_b
        self.assertFalse(self.app.note_reactivation_pending)

        with (
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=sticky_notes.DWM_CLOAKED_SHELL),
            patch.object(note, "ensure_visible") as ensure_visible_mock,
        ):
            note._on_window_unmap(SimpleNamespace())
            self.pump(6)

        ensure_visible_mock.assert_not_called()
        self.assertFalse(self.app.note_reactivation_pending)

    def test_window_unmap_still_restores_hidden_shell_cloaked_window(self):
        note = self.note_b
        self.assertFalse(self.app.note_reactivation_pending)

        with (
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=0),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=sticky_notes.DWM_CLOAKED_SHELL),
            patch.object(note, "ensure_visible") as ensure_visible_mock,
        ):
            note._on_window_unmap(SimpleNamespace())
            self.pump(6)

        ensure_visible_mock.assert_called_once_with()
        self.assertTrue(self.app.note_reactivation_pending)

    def test_destroy_cancels_tracked_window_callbacks(self):
        note = self.note_b
        note._trait_after_ids = ["after#1", "after#2"]
        note._trait_after_ids_by_key = {"ensure_visible": "after#1", "desktop_override_lift": "after#2"}

        with (
            patch.object(note.window, "after_cancel") as after_cancel_mock,
            patch.object(note.window, "destroy") as destroy_mock,
        ):
            note.destroy()

        after_cancel_mock.assert_any_call("after#1")
        after_cancel_mock.assert_any_call("after#2")
        destroy_mock.assert_called_once_with()
        self.assertEqual(note._trait_after_ids_by_key, {})

    def test_under_desktop_override_followup_lift_skips_when_state_changes_before_idle(self):
        note = self.note_b
        note.layer_mode = "under"
        note.desktop_override_active = True

        with (
            patch.object(note.window, "attributes"),
            patch.object(sticky_notes.user32, "SetWindowPos", return_value=1),
            patch.object(note.window, "lift") as lift_mock,
        ):
            note._apply_under_desktop_override(int(note.window.winfo_id()))
            note.desktop_override_active = False
            note.layer_mode = "over"
            self.pump(6)

        lift_mock.assert_not_called()

    def test_under_desktop_override_records_reapply_time(self):
        note = self.note_b
        note.layer_mode = "under"
        note.desktop_override_active = True

        with (
            patch.object(note.window, "attributes"),
            patch.object(sticky_notes.user32, "SetWindowPos", return_value=1),
            patch.object(sticky_notes.time, "monotonic", return_value=123.5),
        ):
            note._apply_under_desktop_override(int(note.window.winfo_id()))

        self.assertEqual(note.last_desktop_override_apply_at, 123.5)

    def test_activation_promotes_over_note_to_topmost_without_touching_all_notes(self):
        note = self.note_b
        note.layer_mode = "over"
        note.desktop_override_active = True

        with (
            patch.object(sticky_notes, "get_tk_root_window", return_value=4321),
            patch.object(note.window, "attributes") as attributes_mock,
            patch.object(sticky_notes.user32, "SetWindowPos", return_value=1) as set_pos,
        ):
            note._promote_for_activation()

        self.assertFalse(note.desktop_override_active)
        attributes_mock.assert_called_once_with("-topmost", True)
        set_pos.assert_called_once_with(
            4321,
            sticky_notes.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            sticky_notes.SWP_NOMOVE
            | sticky_notes.SWP_NOSIZE
            | sticky_notes.SWP_NOACTIVATE
            | sticky_notes.SWP_FRAMECHANGED,
        )

    def test_activation_promotes_under_note_within_current_stack(self):
        note = self.note_b
        note.layer_mode = "under"
        note.desktop_override_active = False

        with (
            patch.object(sticky_notes, "get_tk_root_window", return_value=4321),
            patch.object(note.window, "attributes") as attributes_mock,
            patch.object(sticky_notes.user32, "SetWindowPos", return_value=1) as set_pos,
        ):
            note._promote_for_activation()

        attributes_mock.assert_called_once_with("-topmost", False)
        set_pos.assert_called_once_with(
            4321,
            sticky_notes.HWND_TOP,
            0,
            0,
            0,
            0,
            sticky_notes.SWP_NOMOVE
            | sticky_notes.SWP_NOSIZE
            | sticky_notes.SWP_NOACTIVATE
            | sticky_notes.SWP_FRAMECHANGED,
        )

    def test_ui_behavior_tests_do_not_call_sync_focus_state_directly(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        violations: list[str] = []

        class _Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.current_class: str | None = None
                self.current_function: str | None = None

            def visit_ClassDef(self, node):
                previous_class = self.current_class
                self.current_class = node.name
                self.generic_visit(node)
                self.current_class = previous_class

            def visit_FunctionDef(self, node):
                previous_function = self.current_function
                self.current_function = node.name
                self.generic_visit(node)
                self.current_function = previous_function

            def visit_Call(self, node):
                if (
                    self.current_class == "StickyNoteUiTests"
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_sync_focus_state"
                ):
                    violations.append(f"{self.current_function}:{node.lineno}")
                self.generic_visit(node)

        _Visitor().visit(tree)
        self.assertEqual(violations, [])

    def test_behavior_and_hotkey_tests_do_not_use_setup_only_focus_helpers(self):
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        keywords = ("click", "drag", "header", "reopen", "switch", "control_", "non_latin_control")
        violations: list[str] = []

        class _Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.current_function: str | None = None

            def visit_FunctionDef(self, node):
                previous_function = self.current_function
                self.current_function = node.name
                self.generic_visit(node)
                self.current_function = previous_function

            def visit_Call(self, node):
                if (
                    self.current_function is not None
                    and self.current_function.startswith("test_")
                    and any(keyword in self.current_function for keyword in keywords)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"_setup_only_mark_note_active", "_setup_only_focus_note_text"}
                ):
                    violations.append(f"{self.current_function}:{node.lineno}:{node.func.attr}")
                self.generic_visit(node)

        _Visitor().visit(tree)
        self.assertEqual(violations, [])

    def test_switching_between_notes_updates_controls_via_focus_events_without_manual_sync(self):
        for note in (self.note_a, self.note_b):
            note.text.delete("1.0", "end")
            note.text.insert("1.0", "# Heading\n\nBody")
            note.controls_visible = False
            note._apply_visual_state(resize_window=False)
        self.pump()

        self._set_active_note_via_focus_events(self.note_a)
        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

        self._set_active_note_via_focus_events(self.note_b)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(self.note_a.controls_visible)
        self.assertTrue(self.note_b.controls_visible)
        self.assertEqual(self.note_b.text.winfo_manager(), "pack")
        self.assertFalse(self.note_b.preview.winfo_manager())
        self.assertIs(self.app.root.focus_get(), self.note_b.text)

    def test_core_ux_sanity_matrix_background_safe(self):
        def assert_readonly_after_collapsed_open(note, source_text: str) -> None:
            note.text.delete("1.0", "end")
            note.text.insert("1.0", source_text)
            self.pump()
            self._set_active_note_via_focus_events(note)
            note.toggle_collapsed()
            self.pump()

            self._reopen_collapsed_note_via_header_click(note)

            self.assertFalse(note.is_collapsed)
            self.assertFalse(note.controls_visible)
            self.assertTrue(note.passive_header_reopen_active)
            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertFalse(note.text.winfo_manager())
            self.assertIsNot(self.app.root.focus_get(), note.text)

            note.preview.event_generate("<ButtonPress-1>", x=5, y=5)
            self.pump(6)

            self.assertTrue(note.controls_visible)
            self.assertEqual(note.text.winfo_manager(), "pack")
            self.assertIs(self.app.root.focus_get(), note.text)

        assert_readonly_after_collapsed_open(self.note_b, "# Heading\n\nBody")
        assert_readonly_after_collapsed_open(self.note_b, "Plain body")

        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        starting_theme = note.theme_id
        note.cycle_theme()
        self.pump(6)
        self.assertNotEqual(note.theme_id, starting_theme)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.controls_visible)

        result = note._hotkey_control_keypress(self._control_key_event(keysym="b", keycode=66))
        self.pump(6)
        self.assertEqual(result, "break")
        self.assertTrue(note.controls_visible)
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), note.text)

        note.text.delete("1.0", "end")
        self.app.root.focus_set()
        self.pump(6)
        result = self.app._global_control_keypress(
            self._control_key_event(keysym="I", keycode=73, shift=True),
        )
        self.pump(6)
        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt text](path-or-url)")
        self.assertIs(self.app.root.focus_get(), note.text)

        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("https://example.com/docs")
        note.text.delete("1.0", "end")
        result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump(6)
        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[docs](https://example.com/docs)")

        if sticky_notes.Image is not None and sticky_notes.ImageTk is not None and sticky_notes.ImageGrab is not None:
            image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+Xk7sAAAAASUVORK5CYII="
            original_app_dir = self.app.app_dir
            original_attachments_dir = self.app.attachments_dir
            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    self._use_temp_app_dir(tmp_dir)
                    image_path = Path(tmp_dir) / "My File (1).png"
                    text_path = Path(tmp_dir) / "Read me (draft).txt"
                    image_path.write_bytes(base64.b64decode(image_b64))
                    text_path.write_text("hello", encoding="utf-8")
                    note.text.delete("1.0", "end")

                    with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=[str(image_path), str(text_path)]):
                        result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
                    self.pump(6)

                    inserted = note.text.get("1.0", "end-1c")
                    self.assertEqual(result, "break")
                    self.assertIn("![My File (1)](attachments/My%20File%20%281%29.png)", inserted)
                    self.assertIn("[Read me (draft).txt](attachments/Read%20me%20%28draft%29.txt)", inserted)
                    self.assertTrue((self.app.attachments_dir / "My File (1).png").exists())
                    self.assertTrue((self.app.attachments_dir / "Read me (draft).txt").exists())

                    self._setup_only_enter_nonediting_preview(note)
                    self.pump(6)
                    self.assertEqual(note.preview.winfo_manager(), "pack")
                    self.assertTrue(note.preview.image_names())
                    self.assertIn("Read me (draft).txt", note.preview.get("1.0", "end-1c"))
            finally:
                self.app.app_dir = original_app_dir
                self.app.attachments_dir = original_attachments_dir
                self.app.markdown_image_cache.clear()

        self._reset_note_to_edit_mode(self.note_a, "A edit body")
        self._reset_note_to_edit_mode(self.note_b, "B edit body")
        for _ in range(4):
            self._set_active_note_via_focus_events(self.note_b)
            self._set_active_note_via_focus_events(self.note_a)
        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)

        self.note_a.layer_mode = "under"
        self.note_a.desktop_override_active = True
        self.note_a.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        self.note_a.last_desktop_override_apply_at = 100.0
        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes.time, "monotonic", return_value=100.6),
            patch.object(self.note_a, "_apply_window_layer") as apply_layer,
        ):
            for _ in range(3):
                self.note_a.ensure_visible(desktop_mode=True)
        apply_layer.assert_not_called()

    def test_clicking_inactive_collapsed_header_expands_without_editor_focus_and_keeps_markdown_preview(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self.note_b.toggle_collapsed()
        self.pump()
        self._set_active_note_via_focus_events(self.note_a)
        self._reopen_collapsed_note_via_header_click(self.note_b)
        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertTrue(self.note_b._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_clicking_active_collapsed_header_expands_without_editor_focus_and_keeps_markdown_preview(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(self.note_b)
        self.note_b.toggle_collapsed()
        self.pump()
        self._reopen_collapsed_note_via_header_click(self.note_b)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertTrue(self.note_b._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_clicking_plain_text_collapsed_header_expands_to_readonly_preview_not_editor(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "Plain body")
        self.pump()
        self._set_active_note_via_focus_events(self.note_b)
        self.note_b.toggle_collapsed()
        self.pump()

        self._reopen_collapsed_note_via_header_click(self.note_b)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertFalse(self.note_b.controls_visible)
        self.assertTrue(self.note_b.passive_header_reopen_active)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertFalse(self.note_b.text.winfo_manager())
        self.assertEqual(self.note_b.preview.get("1.0", "end-1c"), "Plain body")
        self.assertTrue(self.note_b._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_passive_reopen_survives_focus_bounce_between_notes_without_manual_sync(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self.note_b.toggle_collapsed()
        self.pump()

        self._set_active_note_via_focus_events(self.note_a)
        self._reopen_collapsed_note_via_header_click(self.note_b)

        self.assertTrue(self.note_b.passive_header_reopen_active)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

        self._set_active_note_via_focus_events(self.note_a)
        self._focus_note_window_via_focus_events(self.note_b)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertTrue(self.note_b.passive_header_reopen_active)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertTrue(self.note_b._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_passive_reopen_ignores_transient_text_focus_and_keeps_preview_visible(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self.note_b.toggle_collapsed()
        self.pump()

        self._reopen_collapsed_note_via_header_click(self.note_b)

        self.note_b.controls_visible = True
        self.note_b.text.focus_force()
        self.pump(6)

        self.assertTrue(self.note_b.passive_header_reopen_active)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertFalse(self.note_b.text.winfo_manager())
        self.assertTrue(self.note_b._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_nonediting_preview_repair_hides_controls_through_intent_helper(self):
        note = self.note_b
        note.is_collapsed = False
        note.passive_header_reopen_active = True
        note.active_preview_mode_active = False
        note.controls_visible = True

        with (
            patch.object(note, "_clear_hidden_text_selection") as clear_selection,
            patch.object(note, "_cancel_pending_text_focus") as cancel_text_focus,
        ):
            note._enforce_nonediting_preview_visual_state()

        self.assertFalse(note.controls_visible)
        self.assertTrue(note.passive_header_reopen_active)
        self.assertFalse(note.active_preview_mode_active)
        clear_selection.assert_not_called()
        cancel_text_focus.assert_not_called()

    def test_hiding_controls_on_active_markdown_note_moves_focus_off_hidden_editor(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)

        result = note._hotkey_hide_controls(None)
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(self.app.last_active_note_id, note.note_id)
        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertTrue(note._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_active_markdown_preview_ignores_transient_text_focus_and_keeps_preview_visible(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)

        result = note._hotkey_hide_controls(None)
        self.pump(6)

        self.assertEqual(result, "break")
        note.text.focus_force()
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, note.note_id)
        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertTrue(note._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_cycle_theme_followup_focus_does_not_override_later_hide_controls_intent(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)

        note.cycle_theme()
        self.assertIsNotNone(note._text_focus_after_id)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertTrue(note.active_preview_mode_active)
        self.assertTrue(note._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), note.text)
        self.assertIsNone(note._text_focus_after_id)
        self.assertIsNone(note._text_focus_after_mode)

    def test_toggle_layer_followup_focus_does_not_override_later_hide_controls_intent(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)

        note.toggle_layer()
        self.assertIsNotNone(note._text_focus_after_id)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertTrue(note.active_preview_mode_active)
        self.assertTrue(note._focus_inside_note())
        self.assertIsNot(self.app.root.focus_get(), note.text)
        self.assertIsNone(note._text_focus_after_id)
        self.assertIsNone(note._text_focus_after_mode)

    def test_cycle_theme_from_active_preview_preserves_preview_mode(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        starting_theme = note.theme_id
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        note.cycle_theme()
        self.pump(6)

        self.assertNotEqual(note.theme_id, starting_theme)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)
        self.assertIsNone(note._text_focus_after_id)
        self.assertIsNone(note._text_focus_after_mode)

    def test_toggle_layer_hotkey_from_active_preview_preserves_preview_mode(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        starting_layer = note.layer_mode
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        result = note._hotkey_control_keypress(self._control_key_event(keysym="l", keycode=76))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertNotEqual(note.layer_mode, starting_layer)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)
        self.assertIsNone(note._text_focus_after_id)
        self.assertIsNone(note._text_focus_after_mode)

    def test_control_b_hotkey_from_active_preview_reenters_editor_mode(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        result = note._hotkey_control_keypress(self._control_key_event(keysym="b", keycode=66))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertTrue(note.controls_visible)
        self.assertFalse(note.passive_header_reopen_active)
        self.assertFalse(note.active_preview_mode_active)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nBody****")

    def test_insert_link_command_from_active_preview_reenters_editor_mode(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        note._insert_markdown_link()
        self.pump(6)

        self.assertTrue(note.controls_visible)
        self.assertFalse(note.passive_header_reopen_active)
        self.assertFalse(note.active_preview_mode_active)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nBody[link text](https://example.com)")

    def test_undo_hotkey_from_active_preview_reenters_editor_mode(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        note.text.edit_reset()
        note.text.edit_modified(False)
        note.text.insert("end-1c", "!")
        self.pump()
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        result = note._hotkey_control_keypress(self._control_key_event(keysym="z", keycode=90))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertTrue(note.controls_visible)
        self.assertFalse(note.passive_header_reopen_active)
        self.assertFalse(note.active_preview_mode_active)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nBody")

    def test_copy_without_selection_from_active_preview_keeps_preview_visible(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        note._edit_copy()
        self.pump(6)

        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_copy_hotkey_with_preview_selection_copies_visible_text_without_editing(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody text")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        preview_index = note.preview.search("Body", "1.0", stopindex="end")
        self.assertTrue(preview_index)
        note.preview.configure(state="normal")
        note.preview.tag_add("sel", preview_index, f"{preview_index}+4c")
        note.preview.configure(state="disabled")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("stale")

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="c", keycode=67, widget=note.preview),
        )
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(self.app.root.clipboard_get(), "Body")
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

    def test_copy_hotkey_with_hidden_editor_selection_from_active_preview_ignores_source_selection(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        note.text.tag_add("sel", "3.0", "3.4")
        note.text.mark_set("insert", "3.4")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("stale")

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="c", keycode=67, widget=note.preview),
        )
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(self.app.root.clipboard_get(), "stale")
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

    def test_context_menu_with_hidden_editor_selection_from_active_preview_ignores_source_selection(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        note.text.tag_add("sel", "3.0", "3.4")
        note.text.mark_set("insert", "3.4")

        note._refresh_context_menu_state()

        self.assertEqual(note._menu.entrycget(note._menu_indices["copy"], "state"), "disabled")
        self.assertEqual(note._menu.entrycget(note._menu_indices["cut"], "state"), "disabled")

    def test_preview_selection_enables_context_menu_copy_only(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody text")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        preview_index = note.preview.search("Body", "1.0", stopindex="end")
        self.assertTrue(preview_index)
        note.preview.configure(state="normal")
        note.preview.tag_add("sel", preview_index, f"{preview_index}+4c")
        note.preview.configure(state="disabled")

        note._refresh_context_menu_state()

        self.assertEqual(note._menu.entrycget(note._menu_indices["copy"], "state"), "normal")
        self.assertEqual(note._menu.entrycget(note._menu_indices["cut"], "state"), "disabled")

    def test_select_all_then_copy_in_preview_targets_visible_preview_text(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody text")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        preview_text = note.preview.get("1.0", "end-1c")
        self.assertIn("Heading", preview_text)
        self.assertIn("Body text", preview_text)

        select_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="a", keycode=65, widget=note.preview),
        )
        self.pump(6)
        copy_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="c", keycode=67, widget=note.preview),
        )
        self.pump(6)

        self.assertEqual(select_result, "break")
        self.assertEqual(copy_result, "break")
        self.assertEqual(note.preview.get("sel.first", "sel.last"), preview_text)
        self.assertEqual(self.app.root.clipboard_get(), preview_text)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

    def test_select_all_copy_in_preview_omits_collapsed_details_body(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>More</summary>\nHidden body\n</details>\n\nVisible")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        preview_text = note.preview.get("1.0", "end-1c")
        self.assertIn("More", preview_text)
        self.assertIn("Hidden body", preview_text)
        self.assertIn("Visible", preview_text)

        select_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="a", keycode=65, widget=note.preview),
        )
        self.pump(6)
        copy_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="c", keycode=67, widget=note.preview),
        )
        self.pump(6)
        clipboard_text = self.app.root.clipboard_get()

        self.assertEqual(select_result, "break")
        self.assertEqual(copy_result, "break")
        self.assertIn("More", clipboard_text)
        self.assertIn("Visible", clipboard_text)
        self.assertNotIn("Hidden body", clipboard_text)
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

    def test_paste_hotkey_with_empty_clipboard_from_active_preview_keeps_preview_visible(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        note.window.clipboard_clear()

        result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nBody")

    def test_paste_hotkey_with_plain_text_from_active_preview_reenters_editor_mode(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        note.window.clipboard_clear()
        note.window.clipboard_append("ZZ")

        result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertTrue(note.controls_visible)
        self.assertFalse(note.passive_header_reopen_active)
        self.assertFalse(note.active_preview_mode_active)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nBodyZZ")

    def test_paste_hotkey_with_html_clipboard_from_active_preview_preserves_formatting(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        note.window.clipboard_clear()
        note.window.clipboard_append("Bold and italic link")

        with patch.object(
            sticky_notes,
            "windows_clipboard_html_fragment",
            return_value='<p><strong>Bold</strong> and <em>italic</em> '
            '<a href="https://example.com/docs">link</a></p>',
        ):
            result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertTrue(note.controls_visible)
        self.assertFalse(note.active_preview_mode_active)
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertEqual(
            note.text.get("1.0", "end-1c"),
            "# Heading\n\nBody**Bold** and *italic* [link](https://example.com/docs)",
        )

    def test_html_clipboard_paste_mixed_list_plain_lines_renders_plain_lines_outside_list(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.mark_set("insert", "1.0")
        note.window.clipboard_clear()
        note.window.clipboard_append("Line A Bullet 1 Line B")

        with patch.object(
            sticky_notes,
            "windows_clipboard_html_fragment",
            return_value="<p>Line A</p><ul><li>Bullet 1</li></ul><p>Line B</p><p>Line C</p>",
        ):
            result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "Line A\n- Bullet 1\n\nLine B\nLine C")
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        self.assertEqual(note.preview.get("1.0", "end-1c"), "Line A\n• Bullet 1\n\nLine B\nLine C")

    def test_html_clipboard_paste_blockquote_and_ordered_start_render_with_closed_scopes(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.mark_set("insert", "1.0")
        note.window.clipboard_clear()
        note.window.clipboard_append("Quote After Second Done")

        with patch.object(
            sticky_notes,
            "windows_clipboard_html_fragment",
            return_value=(
                "<blockquote><p>Quote</p></blockquote>"
                "<p>After</p>"
                '<ol start="2"><li>Second</li></ol>'
                "<p>Done</p>"
            ),
        ):
            result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "> Quote\n\nAfter\n\n2. Second\n\nDone")
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        self.assertEqual(note.preview.get("1.0", "end-1c"), "| Quote\n\nAfter\n\n2. Second\n\nDone")

    def test_control_v_prefers_html_clipboard_link_text_over_plain_url(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.window.clipboard_clear()
        note.window.clipboard_append("https://example.com/docs")

        with patch.object(
            sticky_notes,
            "windows_clipboard_html_fragment",
            return_value='<a href="https://example.com/docs">Reference docs</a>',
        ):
            result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[Reference docs](https://example.com/docs)")

    def test_control_v_empty_html_clipboard_falls_back_to_plain_url(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.window.clipboard_clear()
        note.window.clipboard_append("https://example.com/docs")

        with patch.object(
            sticky_notes,
            "windows_clipboard_html_fragment",
            return_value="<style>.ignored { color: red; }</style>",
        ):
            result = note._hotkey_control_keypress(self._control_key_event(keysym="v", keycode=86))
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[docs](https://example.com/docs)")

    def test_hiding_controls_clears_hidden_text_selection(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        note.text.tag_add("sel", "3.0", "3.4")
        note.text.mark_set("insert", "3.4")
        self.assertTrue(bool(note.text.tag_ranges("sel")))

        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)

        self.assertFalse(bool(note.text.tag_ranges("sel")))
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")

    def test_cut_hotkey_with_hidden_selection_from_active_preview_keeps_preview_visible(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(note)
        note.text.tag_add("sel", "3.0", "3.4")
        note.text.mark_set("insert", "3.4")

        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump(6)
        note.text.tag_add("sel", "3.0", "3.4")
        note.text.mark_set("insert", "3.4")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("stale")

        result = note._hotkey_control_keypress(self._control_key_event(keysym="x", keycode=88))
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(self.app.root.clipboard_get(), "stale")
        self.assertFalse(note.controls_visible)
        self.assertTrue(note.active_preview_mode_active)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nBody")

    def test_passive_reopen_clears_hidden_text_selection(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self._set_active_note_via_focus_events(self.note_b)
        self.note_b.text.tag_add("sel", "3.0", "3.4")
        self.note_b.text.mark_set("insert", "3.4")
        self.assertTrue(bool(self.note_b.text.tag_ranges("sel")))

        self.note_b.toggle_collapsed()
        self.pump()
        self._reopen_collapsed_note_via_header_click(self.note_b)

        self.assertFalse(bool(self.note_b.text.tag_ranges("sel")))
        self.assertTrue(self.note_b.passive_header_reopen_active)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")

    def test_clicking_preview_after_collapsed_header_reopen_enters_editor_mode(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()
        self.note_b.toggle_collapsed()
        self.pump()

        self._reopen_collapsed_note_via_header_click(self.note_b)

        heading_index = self.note_b.preview.search("Heading", "1.0", stopindex="end")
        bbox = self.note_b.preview.bbox(heading_index)
        self.assertIsNotNone(bbox)
        self.note_b.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump(6)

        self.assertTrue(self.note_b.controls_visible)
        self.assertFalse(self.note_b.preview.winfo_manager())
        self.assertEqual(self.note_b.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), self.note_b.text)

    def test_hotkey_hide_controls_calls_hide_controls_and_returns_break(self):
        note = self.note_a
        with patch.object(note, "hide_controls") as hide_controls_mock:
            result = note._hotkey_hide_controls(None)

        self.assertEqual(result, "break")
        hide_controls_mock.assert_called_once_with()

    def test_clicking_inactive_expanded_preview_enters_editor_mode(self):
        self._prepare_markdown_preview_note(self.note_b)
        self._set_active_note_via_focus_events(self.note_a)

        heading_index = self.note_b.preview.search("Heading", "1.0", stopindex="end")
        bbox = self.note_b.preview.bbox(heading_index)
        self.assertIsNotNone(bbox)

        self.note_b.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_b.text)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertTrue(self.note_b.controls_visible)
        self.assertFalse(self.note_b.preview.winfo_manager())

    def test_inactive_preview_edit_focus_does_not_steal_focus_back_after_user_switches_notes(self):
        self._prepare_markdown_preview_note(self.note_b)
        self._set_active_note_via_focus_events(self.note_a)

        heading_index = self.note_b.preview.search("Heading", "1.0", stopindex="end")
        bbox = self.note_b.preview.bbox(heading_index)
        self.assertIsNotNone(bbox)

        self.note_b.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.is_collapsed)
        self.assertIsNot(self.app.root.focus_get(), self.note_b.text)

    def test_passive_reopen_followup_focus_does_not_steal_focus_back_after_user_switches_notes(self):
        self.note_b.text.delete("1.0", "end")
        self.note_b.text.insert("1.0", "# Heading\n\nBody")
        self.pump()

        self._set_active_note_via_focus_events(self.note_b)
        self.note_b.toggle_collapsed()
        self.pump()

        self.note_b.header.event_generate("<ButtonPress-1>", x=10, y=8)
        self.note_b.header.event_generate("<ButtonRelease-1>", x=10, y=8)
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)
        self.assertEqual(self.note_b.preview.winfo_manager(), "pack")
        self.assertTrue(self.note_b.passive_header_reopen_active)

    def test_focus_note_after_batch_change_does_not_steal_focus_back_after_user_switches_notes(self):
        self._set_active_note_via_focus_events(self.note_a)

        self.app._focus_note_after_batch_change(self.note_b)
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_renew_existing_instance_followup_focus_does_not_steal_focus_back_after_user_switches_notes(self):
        self._set_active_note_via_focus_events(self.note_b)

        self.app._renew_existing_instance()
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_focus_note_after_batch_change_cancels_stale_focus_sync_on_previous_note(self):
        self._set_active_note_via_focus_events(self.note_a)
        self.note_a._schedule_focus_sync()

        self.app._focus_note_after_batch_change(self.note_b)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_b.text)
        self.assertFalse(self.note_a.controls_visible)
        self.assertTrue(self.note_b.controls_visible)

    def test_renew_existing_instance_cancels_stale_focus_sync_on_previous_note(self):
        self._set_active_note_via_focus_events(self.note_a)
        self.note_a._schedule_focus_sync()
        self.app.last_active_note_id = self.note_b.note_id

        self.app._renew_existing_instance()
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_b.text)
        self.assertFalse(self.note_a.controls_visible)
        self.assertTrue(self.note_b.controls_visible)

    def test_cycle_theme_followup_focus_does_not_steal_focus_back_after_user_switches_notes(self):
        self._set_active_note_via_focus_events(self.note_b)

        self.note_b.cycle_theme()
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_toggle_layer_followup_focus_does_not_steal_focus_back_after_user_switches_notes(self):
        self._set_active_note_via_focus_events(self.note_b)

        self.note_b.toggle_layer()
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_expand_with_default_focus_if_needed_does_not_steal_focus_back_after_user_switches_notes(self):
        self._set_active_note_via_focus_events(self.note_b)
        self.note_b.toggle_collapsed()
        self.pump()

        self.note_b.toggle_collapsed()
        self.note_a.text.event_generate("<ButtonPress-1>", x=4, y=4)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_a.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.is_collapsed)
        self.assertTrue(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_cycle_theme_scheduled_focus_if_needed_skips_note_that_lost_active_ownership(self):
        self.note_a.window.focus_force()
        self.pump(3)

        self.note_a.cycle_theme()
        self.app.mark_note_active(self.note_b.note_id)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertIs(self.app.root.focus_get(), self.note_a.window)
        self.assertIsNot(self.app.root.focus_get(), self.note_a.text)
        self.assertFalse(self.note_a.controls_visible)
        self.assertFalse(self.note_b.controls_visible)

    def test_plain_text_note_keeps_editor_visible_when_inactive(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "plain body text")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertFalse(note.preview.winfo_manager())

    def test_plain_text_note_with_emoji_uses_rendered_preview_when_inactive(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Ship 😀 now")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertFalse(note.text.winfo_manager())
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertEqual(note.preview.get("1.0", "end-1c"), "Ship  now")
        image_entries = [entry for entry in note.preview.dump("1.0", "end", image=True) if entry[0] == "image"]
        self.assertEqual(len(image_entries), 1)
        self.assertIn(("😀", sticky_notes.EMOJI_IMAGE_FONT_SIZE), note._rich_emoji_images)

    def test_active_editor_tags_emojis_without_embedding_images(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Edit 😀 safely")
        self.pump()

        emoji_index = note.text.search("😀", "1.0", stopindex="end")
        self.assertTrue(emoji_index)
        self.assertIn(sticky_notes.EDITOR_EMOJI_TAG, note.text.tag_names(emoji_index))
        self.assertEqual(note.text.tag_cget(sticky_notes.EDITOR_EMOJI_TAG, "font"), str(note.emoji_font))
        self.assertEqual(note.text.get("1.0", "end-1c"), "Edit 😀 safely")
        self.assertFalse(note.text.image_names())

    def test_editor_emoji_tag_refresh_preserves_editing_state(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "before 😀 after")
        self.pump()

        note.text.tag_add("sel", "1.0", "1.6")
        note.text.mark_set("anchor", "1.0")
        note.text.mark_set("insert", "1.6")
        note.text.edit_modified(False)
        note._refresh_editor_emoji_tags()

        self.assertEqual(note.text.index("insert"), "1.6")
        self.assertEqual(note.text.index("anchor"), "1.0")
        self.assertEqual(note.text.index("sel.first"), "1.0")
        self.assertEqual(note.text.index("sel.last"), "1.6")
        self.assertFalse(note.text.edit_modified())
        self.assertEqual(note.text.get("1.0", "end-1c"), "before 😀 after")
        self.assertFalse(note.text.image_names())

        note.text.tag_remove("sel", "1.0", "end")
        note.text.insert("end-1c", " ✅")
        self.pump()

        check_index = note.text.search("✅", "1.0", stopindex="end")
        self.assertTrue(check_index)
        self.assertIn(sticky_notes.EDITOR_EMOJI_TAG, note.text.tag_names(check_index))
        self.assertEqual(note.text.get("1.0", "end-1c"), "before 😀 after ✅")
        self.assertFalse(note.text.image_names())

    def test_markdown_note_uses_rendered_preview_when_inactive_and_preserves_source(self):
        note = self.note_a
        source = "# Preview title\n\nBody with **bold** text"
        note.text.delete("1.0", "end")
        note.text.insert("1.0", source)
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertFalse(note.text.winfo_manager())
        self.assertEqual(note.preview.winfo_manager(), "pack")
        preview_text = note.preview.get("1.0", "end-1c")
        self.assertIn("Preview title", preview_text)
        self.assertNotIn("# Preview title", preview_text)
        self.assertEqual(note.snapshot()["text"], source)

        note.controls_visible = True
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")

    def test_active_markdown_note_uses_full_raw_editor(self):
        note = self.note_a
        note.window.geometry("420x260+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- one\n- two\n- three\n- four\n- five")
        note.text.mark_set("insert", "4.0")
        self.pump()

        note.controls_visible = True
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertEqual(note.text.get("1.0", "end-1c"), "- one\n- two\n- three\n- four\n- five")
        self.assertEqual(note.text.index("insert"), "4.0")

    def test_inline_html_markdown_preview_applies_styles(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<strong>Bold</strong> <u>Under</u>")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        bold_index = note.preview.search("Bold", "1.0", stopindex="end")
        underline_index = note.preview.search("Under", "1.0", stopindex="end")
        self.assertIn("md_b", note.preview.tag_names(bold_index))
        self.assertIn("md_u", note.preview.tag_names(underline_index))

    def test_self_closing_inline_html_tag_does_not_leak_formatting_state(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<em/>plain")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        plain_index = note.preview.search("plain", "1.0", stopindex="end")
        self.assertTrue(plain_index)
        self.assertNotIn("md_i", note.preview.tag_names(plain_index))

    def test_clicking_active_markdown_preview_restores_editor_focus(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Title\n\nBody with **bold** text")
        self.pump()

        self._set_active_note_via_focus_events(note)
        note._hotkey_hide_controls(None)
        self.pump(6)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertTrue(note.active_preview_mode_active)

        note.preview.event_generate("<ButtonPress-1>", x=5, y=5)
        self.pump(6)

        self.assertTrue(note.controls_visible)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(note.window.focus_get(), note.text)

    def test_live_markdown_overlay_handles_missing_preview_bbox_when_enabled(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "one\ntwo\nthree\nfour\nfive")
        note.text.mark_set("insert", "4.0")
        note.text.pack_forget()
        note.preview.pack(fill="both", expand=True)
        note._render_preview_surface()
        self.pump()

        with (
            patch.object(type(note), "_should_show_live_markdown_preview", return_value=True),
            patch.object(note.preview, "dlineinfo", return_value=None),
        ):
            note._refresh_live_markdown_editor_overlay()
            self.pump()

        self.assertEqual(note.text.winfo_manager(), "place")
        place_info = note.text.place_info()
        self.assertEqual(int(place_info["x"]), 0)
        self.assertEqual(int(place_info["width"]), note.preview.winfo_width())
        self.assertGreaterEqual(int(place_info["y"]), 0)
        self.assertLessEqual(int(place_info["height"]), note.preview.winfo_height())

    def test_preview_position_to_source_index_mapping_is_bounded(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha\nbeta gamma\nthird line")
        note.text.pack_forget()
        note.preview.pack(fill="both", expand=True)
        note._render_preview_surface()
        self.pump()

        beta_index = note.preview.search("beta", "1.0", stopindex="end")
        self.assertTrue(beta_index)
        bbox = note.preview.bbox(beta_index)
        self.assertIsNotNone(bbox)

        source_index = note._source_index_for_preview_position(bbox[0] + 2, bbox[1] + 2)

        self.assertIsNotNone(source_index)
        source_line, source_col = str(source_index).split(".")
        self.assertEqual(int(source_line), 2)
        self.assertGreaterEqual(int(source_col), 0)
        self.assertLessEqual(int(source_col), len("beta gamma"))

    def test_clicking_inactive_markdown_preview_enters_editor_mode(self):
        note = self.note_b
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Title\n\nBody with **bold** text")
        self.pump()
        self._set_active_note_via_focus_events(self.note_a)
        note.controls_visible = False
        note.is_collapsed = False
        note._clear_nonediting_preview_intent()
        note._apply_visual_state(resize_window=False)
        self.pump()
        self.assertEqual(note.preview.winfo_manager(), "pack")

        title_index = note.preview.search("Title", "1.0", stopindex="end")
        bbox = note.preview.bbox(title_index)
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, note.note_id)
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertFalse(note.is_collapsed)
        self.assertTrue(note.controls_visible)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")

    def test_clicking_inactive_plain_text_body_enters_editor_mode(self):
        note = self.note_b
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "plain body text")
        self.pump()
        self._set_active_note_via_focus_events(self.note_a)
        note.controls_visible = False
        note.is_collapsed = False
        note._clear_nonediting_preview_intent()
        note._apply_visual_state(resize_window=False)
        self.pump()
        self.assertEqual(note.text.winfo_manager(), "pack")

        note.text.event_generate("<ButtonPress-1>", x=5, y=5)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, note.note_id)
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertFalse(note.is_collapsed)
        self.assertTrue(note.controls_visible)
        self.assertEqual(note.text.winfo_manager(), "pack")

    def test_clicking_inactive_plain_text_emoji_preview_enters_editor_mode(self):
        note = self.note_b
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Ship 😀 now")
        self.pump()
        self._set_active_note_via_focus_events(self.note_a)
        note.controls_visible = False
        note.is_collapsed = False
        note._clear_nonediting_preview_intent()
        note._apply_visual_state(resize_window=False)
        self.pump()
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())

        note.preview.event_generate("<ButtonPress-1>", x=5, y=5)
        self.pump(6)

        self.assertEqual(self.app.last_active_note_id, note.note_id)
        self.assertIs(self.app.root.focus_get(), note.text)
        self.assertFalse(note.is_collapsed)
        self.assertTrue(note.controls_visible)
        self.assertFalse(note.preview.winfo_manager())
        self.assertEqual(note.text.winfo_manager(), "pack")

    def test_clicking_preview_file_link_opens_file_without_editor_activation(self):
        note = self.note_a
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            file_path = self.app.attachments_dir / "Read me (draft).txt"
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text("hello", encoding="utf-8")
            note.text.delete("1.0", "end")
            note.text.insert(
                "1.0",
                "[Read me (draft).txt](attachments/Read%20me%20%28draft%29.txt)",
            )
            self.pump()
            self._set_active_note_via_focus_events(note)
            note._hotkey_hide_controls(None)
            self.pump(6)

            _, _, bbox = self._first_visible_preview_match(note, ["Read me (draft).txt"])
            with (
                patch.object(sticky_notes.os, "startfile") as startfile_mock,
                patch.object(sticky_notes.webbrowser, "open_new_tab") as web_open_mock,
            ):
                note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
                self.pump(6)

            startfile_mock.assert_called_once_with(str(file_path.resolve()))
            web_open_mock.assert_not_called()
            self.assertFalse(note.controls_visible)
            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertFalse(note.text.winfo_manager())
            self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_clicking_preview_file_url_link_opens_file_without_editor_activation(self):
        note = self.note_a
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            file_path = Path(tmp_dir) / "Loose File (draft).txt"
            file_path.write_text("hello", encoding="utf-8")
            note.text.delete("1.0", "end")
            note.text.insert("1.0", f"[Loose file]({file_path.as_uri()})")
            self.pump()
            self._set_active_note_via_focus_events(note)
            note._hotkey_hide_controls(None)
            self.pump(6)

            _, _, bbox = self._first_visible_preview_match(note, ["Loose file"])
            with (
                patch.object(sticky_notes.os, "startfile") as startfile_mock,
                patch.object(sticky_notes.webbrowser, "open_new_tab") as web_open_mock,
            ):
                note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
                self.pump(6)

            startfile_mock.assert_called_once_with(str(file_path.resolve()))
            web_open_mock.assert_not_called()
            self.assertFalse(note.controls_visible)
            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertFalse(note.text.winfo_manager())
            self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_clicking_preview_url_link_opens_browser_without_editor_activation(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[Docs](https://example.com/docs)")
        self.pump()
        self._set_active_note_via_focus_events(note)
        note._hotkey_hide_controls(None)
        self.pump(6)

        _, _, bbox = self._first_visible_preview_match(note, ["Docs"])
        with patch.object(sticky_notes.webbrowser, "open_new_tab") as web_open_mock:
            note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
            self.pump(6)

        web_open_mock.assert_called_once_with("https://example.com/docs")
        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_clicking_preview_protocol_link_opens_browser_without_local_resolution(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[Email](mailto:person@example.com)")
        self.pump()
        self._set_active_note_via_focus_events(note)
        note._hotkey_hide_controls(None)
        self.pump(6)

        _, _, bbox = self._first_visible_preview_match(note, ["Email"])
        with (
            patch.object(sticky_notes.os, "startfile") as startfile_mock,
            patch.object(sticky_notes.webbrowser, "open_new_tab") as web_open_mock,
        ):
            note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
            self.pump(6)

        web_open_mock.assert_called_once_with("mailto:person@example.com")
        startfile_mock.assert_not_called()
        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertIsNot(self.app.root.focus_get(), note.text)

    def test_markdown_note_with_legacy_formatting_stays_in_editor_when_inactive(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Title\n\nBody")
        note.text.tag_add("fmt_b", "1.0", "1.1")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertFalse(note.preview.winfo_manager())

    def test_markdown_image_is_embedded_in_preview(self):
        note = self.note_a
        image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+Xk7sAAAAASUVORK5CYII="
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            image_path = self.app.attachments_dir / "pixel.png"
            image_path.parent.mkdir(parents=True, exist_ok=True)
            image_path.write_bytes(base64.b64decode(image_b64))

            note.text.delete("1.0", "end")
            note.text.insert("1.0", "![Pixel](attachments/pixel.png)")
            self.pump()

            note.controls_visible = False
            note.is_collapsed = False
            note._apply_visual_state(resize_window=False)
            self.pump()

            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertTrue(note.preview.image_names())

    def test_markdown_missing_image_renders_visible_placeholder_tag(self):
        note = self.note_a
        self._render_preview_text(note, "Before ![Missing asset](missing-image-does-not-exist.png) after")

        preview_text = note.preview.get("1.0", "end-1c")
        self.assertEqual(preview_text, "Before [Image: Missing asset] after")
        missing_index = note.preview.search("[Image: Missing asset]", "1.0", stopindex="end")
        self.assertTrue(missing_index)
        self.assertIn("md_missing_image", note.preview.tag_names(missing_index))

    def test_large_markdown_preview_smoke_stays_bounded_and_structural(self):
        note = self.note_a
        rows = "\n".join(f"| Item {index} | {'x' * 18} |" for index in range(80))
        tasks = "\n".join(f"- [ ] task {index}" for index in range(80))
        long_line = "A" * 4000
        source = (
            "# Large\n\n"
            f"{long_line}\n\n"
            "| Name | Value |\n| --- | --- |\n"
            f"{rows}\n\n"
            f"{tasks}"
        )

        started_at = time.monotonic()
        self._render_preview_text(note, source)
        elapsed = time.monotonic() - started_at

        self.assertLess(elapsed, 5.0)
        self.assertIn("Large", note.preview.get("1.0", "end-1c"))
        self.assertIn("Item 79", note.preview.get("1.0", "end-1c"))
        self.assertGreaterEqual(len(note._preview_task_targets), 80)
        self.assertLessEqual(len(note._preview_task_targets), 200)

    def test_markdown_preview_keeps_paragraph_and_following_list_compact(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Intro\n- one\n- two")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "Intro\n• one\n• two")

    def test_markdown_preview_keeps_heading_and_following_list_compact(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Title\n- one\n- two")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "Title\n• one\n• two")

    def test_markdown_ordered_list_preserves_source_start_attribute(self):
        # Source `5. five\n6. six` must render as 5./6., not renumbered to 1./2.
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "5. five\n6. six")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "5. five\n6. six")

    def test_markdown_preview_keeps_quote_and_following_list_compact(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "> quote\n- one")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "| quote\n• one")

    def test_loose_list_blank_line_does_not_emit_phantom_indented_line(self):
        # Loose-list AST contains `blank_line` between two paragraphs of one
        # item. The list-item child loop used to fall through to the plain-text
        # fallback for `blank_line`, leaving a stray "\n  " (continuation
        # indent + nothing) between the two real lines.
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- Para1\n\n  Para2\n\n- Item2")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        preview_text = note.preview.get("1.0", "end-1c")
        # Lines should be tight; no whitespace-only line between Para1 and Para2.
        lines = preview_text.split("\n")
        for index, line in enumerate(lines):
            if not line.strip() and 0 < index < len(lines) - 1:
                self.assertNotEqual(
                    line,
                    "  ",
                    msg=f"phantom continuation-indent blank line at index {index}: {lines!r}",
                )
        # Both paragraphs of item 1 and item 2 must be present in source order.
        para1 = preview_text.find("Para1")
        para2 = preview_text.find("Para2")
        item2 = preview_text.find("Item2")
        self.assertNotEqual(para1, -1)
        self.assertNotEqual(para2, -1)
        self.assertNotEqual(item2, -1)
        self.assertLess(para1, para2)
        self.assertLess(para2, item2)

    def test_task_list_soft_line_continuation_aligns_after_checkbox(self):
        note = self.note_a
        note.window.geometry("260x240+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] first line\n  second line")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        first_index = note.preview.search("first", "1.0", stopindex="end")
        second_index = note.preview.search("second", "1.0", stopindex="end")
        self.assertTrue(first_index)
        self.assertTrue(second_index)
        first_bbox = note.preview.bbox(first_index)
        second_bbox = note.preview.bbox(second_index)
        self.assertIsNotNone(first_bbox)
        self.assertIsNotNone(second_bbox)
        space_width = max(1, note.base_font.measure(" "))
        self.assertLessEqual(abs(first_bbox[0] - second_bbox[0]), space_width)

    def test_blockquote_preserves_inline_bold_and_link_styling(self):
        # The old block_quote branch flattened children to plain text, dropping
        # bold/italic styling and link tags inside quoted content.
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "> **bold** and [link](https://example.com)")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        preview_text = note.preview.get("1.0", "end-1c")
        self.assertEqual(preview_text, "| bold and link")
        bold_index = note.preview.search("bold", "1.0", stopindex="end")
        link_index = note.preview.search("link", "1.0", stopindex="end")
        self.assertTrue(bold_index)
        self.assertTrue(link_index)
        self.assertIn("md_b", note.preview.tag_names(bold_index))
        # Link tag is dynamic ("md_link_<n>"); confirm at least one is present.
        link_tags = note.preview.tag_names(link_index)
        self.assertTrue(any(name.startswith("md_link_") for name in link_tags))

    def test_markdown_link_title_is_preserved_for_preview_tooltip(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", '[label](https://example.com "Title text")')
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        link_index = note.preview.search("label", "1.0", stopindex="end")
        self.assertTrue(link_index)
        link_target_tags = [
            tag_name
            for tag_name, url in note._preview_link_targets.items()
            if url == "https://example.com"
        ]
        self.assertEqual(len(link_target_tags), 1)
        self.assertIn(link_target_tags[0], note.preview.tag_names(link_index))
        self.assertEqual(note._preview_link_titles[link_target_tags[0]], "Title text")

    def test_blockquote_quoted_task_marker_toggles_correct_source_marker(self):
        # P0-2 regression: a quoted [ ] before an unquoted [ ] used to desync
        # the rendered ordinal vs nth_markdown_task_marker_span counter, so
        # clicking the visible unquoted checkbox toggled the quoted one.
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "> - [ ] quoted\n- [ ] real")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        # Two task ordinals must exist in the rendered preview, matching the
        # two `[ ]` markers in source order.
        self.assertEqual(len(note._preview_task_targets), 2)
        # Toggling ordinal 1 (the SECOND task) must check the unquoted line.
        note._toggle_preview_task(1)
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "> - [ ] quoted\n- [x] real")

    def test_markdown_preview_keeps_single_item_list_link_continuation_in_source_order(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert(
            "1.0",
            "**Finished**\n- item\n[one](https://one.example)\n[two](https://two.example)\nafter\n\nTail",
        )
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(
            note.preview.get("1.0", "end-1c"),
            "Finished\n• item\n  one\n  two\n  after\n\nTail",
        )
        self.assertIn("md_b", note.preview.tag_names("1.0"))
        item_index = note.preview.search("item", "1.0", stopindex="end")
        one_index = note.preview.search("one", "1.0", stopindex="end")
        two_index = note.preview.search("two", "1.0", stopindex="end")
        after_index = note.preview.search("after", "1.0", stopindex="end")
        self.assertTrue(note.preview.compare(item_index, "<", one_index))
        self.assertTrue(note.preview.compare(one_index, "<", two_index))
        self.assertTrue(note.preview.compare(two_index, "<", after_index))

    def test_markdown_preview_keeps_blank_separated_post_list_links_outside_list(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert(
            "1.0",
            "- item\n\n[one](https://one.example)\n[two](https://two.example)\n\nafter",
        )
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "• item\n\none\ntwo\n\nafter")

    def test_markdown_preview_preserves_author_blank_lines_in_view_mode(self):
        cases = [
            (
                "consecutive_blank_lines_between_paragraphs",
                "**one**\n\n\ntwo",
                "one\n\n\ntwo",
            ),
            (
                "explicit_blank_line_before_list",
                "one\n\n- item",
                "one\n\n• item",
            ),
            (
                "multiple_blank_lines_before_list",
                "one\n\n\n- item",
                "one\n\n\n• item",
            ),
            (
                "consecutive_blank_lines_inside_details",
                "<details open>\n<summary>Plan</summary>\n\none\n\n\ntwo\n</details>",
                "▾ Plan\none\n\n\ntwo",
            ),
        ]

        note = self.note_a
        for name, source, expected in cases:
            with self.subTest(name=name):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", source)
                self.pump()

                note.controls_visible = False
                note.is_collapsed = False
                note._apply_visual_state(resize_window=False)
                self.pump()

                self.assertEqual(note.preview.get("1.0", "end-1c"), expected)

    def test_markdown_preview_corpus_preserves_mixed_block_source_order(self):
        note = self.note_a
        task_continuation = note._task_list_continuation_for_rendered_prefix(
            "",
            sticky_notes.TASK_UNCHECKED_SYMBOL,
        )
        cases = [
            (
                "bold_single_item_links_tail",
                "**Done**\n- item\n[one](https://one.example)\n[two](https://two.example)\nafter\n\nTail",
                "Done\n\u2022 item\n  one\n  two\n  after\n\nTail",
            ),
            (
                "heading_single_item_links_tail",
                "# Done\n- item\n[one](https://one.example)\n[two](https://two.example)\nafter",
                "Done\n\u2022 item\n  one\n  two\n  after",
            ),
            (
                "paragraph_two_item_links_tail",
                "Intro\n- item\n- second\n[one](https://one.example)\nafter",
                "Intro\n\u2022 item\n\u2022 second\n  one\n  after",
            ),
            (
                "blank_separated_links_tail",
                "- item\n\n[one](https://one.example)\n[two](https://two.example)\n\nafter",
                "\u2022 item\n\none\ntwo\n\nafter",
            ),
            (
                "task_links_tail",
                "- [ ] todo\n[one](https://one.example)\nafter",
                f" todo\n{task_continuation}one\n{task_continuation}after",
            ),
            (
                "ordered_links_tail",
                "1. first\n[two](https://two.example)\nafter",
                "1. first\n   two\n   after",
            ),
            (
                "quote_then_list_links_tail",
                "> quote\n- item\n[one](https://one.example)\nafter",
                "| quote\n\u2022 item\n  one\n  after",
            ),
        ]

        for name, source, expected in cases:
            with self.subTest(name=name):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", source)
                self.pump()

                note.controls_visible = False
                note.is_collapsed = False
                note._apply_visual_state(resize_window=False)
                self.pump()

                self.assertEqual(note.preview.get("1.0", "end-1c"), expected)

    def test_markdown_preview_file_backed_structural_corpus(self):
        corpus_dir = REPO_ROOT / "tests" / "corpus" / "render"
        note = self.note_a
        for input_path in sorted(corpus_dir.glob("*.md")):
            expected_path = input_path.with_suffix(".expected.json")
            with self.subTest(case=input_path.stem):
                expected = json.loads(expected_path.read_text(encoding="utf-8"))
                self._render_preview_text(note, input_path.read_text(encoding="utf-8"))

                self._assert_preview_structural_expectation(note, expected)

    def test_block_html_preview_preserves_block_boundaries_and_table_cells(self):
        cases = [
            ("div_blocks", "<div>One</div><div>Two</div>", "One\nTwo"),
            ("paragraph_blocks", "<p>One</p><p>Two</p>", "One\nTwo"),
            ("heading_then_paragraph", "<h2>Head</h2><p>Body</p>", "Head\nBody"),
            ("list_items", "<ul><li>One</li><li>Two</li></ul>", "One\nTwo"),
            ("blockquote_paragraphs", "<blockquote><p>Quote</p><p>More</p></blockquote>", "Quote\nMore"),
            (
                "table_rows",
                "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>",
                "A\tB\n1\t2",
            ),
            (
                "markdown_html_paragraph_tail",
                "Intro\n\n<p>HTML one</p><p>HTML two</p>\n\nTail",
                "Intro\n\nHTML one\nHTML two\n\nTail",
            ),
            (
                "details_html_paragraphs",
                "<details open><summary>S</summary>\n<p>A</p><p>B</p>\n</details>",
                "▾ S\nA\nB",
            ),
            (
                "inline_text_then_block_html",
                "prefix text <div>second block</div>",
                "prefix text\nsecond block",
            ),
            ("inline_span_then_paragraph", "<span>tag</span><p>para</p>", "tag\npara"),
            ("inline_text_then_list", "end.<ul><li>x</li></ul>", "end.\nx"),
            ("escaped_html_entity_text", "&lt;p&gt;not a block&lt;/p&gt;", "<p>not a block</p>"),
        ]
        note = self.note_a
        for name, source, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self._render_preview_text(note, source), expected)

    def test_block_html_preview_preserves_inline_formatting_and_link_targets(self):
        note = self.note_a
        self._render_preview_text(
            note,
            '<div><strong>Bold</strong> <a href="https://html.example" title="HTML tip">Link</a></div>',
        )

        self.assertEqual(note.preview.get("1.0", "end-1c"), "Bold Link")
        self.assertIn("Bold", self._preview_snippets_for_tag(note, "md_b"))
        self.assertEqual(set(note._preview_link_targets.values()), {"https://html.example"})
        self.assertIn("HTML tip", set(note._preview_link_titles.values()))

    def test_markdown_preview_renders_task_lists_as_checkboxes(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] todo\n- [x] done")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), " todo\n done")
        self.assertEqual(
            self._preview_task_image_entries(note),
            [
                (str(note._task_status_images["unchecked"]), "1.0"),
                (str(note._task_status_images["checked"]), "2.0"),
            ],
        )

    def test_markdown_preview_renders_inline_emojis_as_rich_images(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Ship 😀 now ✅")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "Ship  now ")
        image_entries = note.preview.dump("1.0", "end", image=True)
        self.assertEqual(len(image_entries), 2)
        self.assertIn(("😀", sticky_notes.EMOJI_IMAGE_FONT_SIZE), note._rich_emoji_images)
        self.assertIn(("✅", sticky_notes.EMOJI_IMAGE_FONT_SIZE), note._rich_emoji_images)

    def test_clicking_task_checkbox_in_markdown_preview_toggles_source_without_activation(self):
        note = self.note_a
        self._set_active_note_via_focus_events(self.note_b)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] todo\n- [x] done")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        _toggle_index, bbox = self._first_visible_preview_task_image_bbox(note, status="unchecked")
        note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "- [x] todo\n- [x] done")
        self.assertEqual(note.preview.get("1.0", "end-1c"), " todo\n done")
        self.assertEqual(
            len(self._preview_task_image_entries(note, status="checked")),
            2,
        )
        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")

    def test_clicking_task_checkbox_in_markdown_preview_preserves_hidden_editor_cursor(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] top\n- [ ] tail")
        note.text.mark_set("insert", "1.7")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        _image_name, tail_index = self._preview_task_image_entries(note, status="unchecked")[1]
        bbox = note.preview.bbox(tail_index)
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self.assertEqual(note.text.index("insert"), "1.7")

    def test_clicking_task_checkbox_in_markdown_preview_preserves_hidden_editor_selection_and_scroll(self):
        note = self.note_a
        note.window.geometry("260x220+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "\n".join(f"- [ ] item {i}" for i in range(1, 80)))
        note.text.tag_add("sel", "2.6", "2.10")
        note.text.mark_set("anchor", "2.6")
        note.text.mark_set("insert", "2.10")
        note.text.yview_moveto(0.55)
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        text_yview_before = note.text.yview()
        toggle_index, bbox = self._first_visible_preview_task_image_bbox(note, status="unchecked")
        self.assertNotEqual(toggle_index, "2.0")
        note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self.assertEqual(
            tuple(str(index) for index in note.text.tag_ranges("sel")),
            ("2.6", "2.10"),
        )
        self.assertEqual(note.text.get("sel.first", "sel.last"), "item")
        self.assertEqual(note.text.index("anchor"), "2.6")
        self.assertEqual(note.text.index("insert"), "2.10")
        self.assertAlmostEqual(note.text.yview()[0], text_yview_before[0], places=3)

    def test_clicking_task_checkbox_in_markdown_preview_preserves_preview_scroll_position(self):
        note = self.note_a
        note.window.geometry("260x220+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "intro\n" + "\n".join(f"- [ ] item {i}" for i in range(1, 80)))
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        note.preview.yview_moveto(0.6)
        self.pump()
        top_index_before = note.preview.index("@0,0")
        _, bbox = self._first_visible_preview_task_image_bbox(note, status="unchecked")
        note.preview.event_generate("<ButtonPress-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self.assertEqual(note.preview.index("@0,0"), top_index_before)

    def test_markdown_preview_renders_nested_lists_and_checklists(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- parent\n  - [ ] child\n  - [x] done")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(note.preview.get("1.0", "end-1c"), "• parent\n   child\n   done")
        self.assertEqual(
            [image_name for image_name, _index in self._preview_task_image_entries(note)],
            [str(note._task_status_images["unchecked"]), str(note._task_status_images["checked"])],
        )

    def test_markdown_preview_uses_compact_table_fallback_in_narrow_note(self):
        note = self.note_a
        note.window.geometry("220x260+80+80")
        note.text.delete("1.0", "end")
        note.text.insert(
            "1.0",
            "| Name | Status |\n| --- | --- |\n| Alpha item | Waiting for review |\n| Beta item | Done |",
        )
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        self.assertEqual(
            note.preview.get("1.0", "end-1c"),
            "1.\n  Name: Alpha item\n  Status: Waiting for review\n\n2.\n  Name: Beta item\n  Status: Done",
        )

    def test_markdown_preview_preserves_inline_formatting_inside_table_cells(self):
        note = self.note_a
        note.window.geometry("620x260+80+80")
        note.text.delete("1.0", "end")
        note.text.insert(
            "1.0",
            "| Style | Target | Code |\n"
            "| --- | --- | --- |\n"
            "| **bold** | [link](http://x.test) | `value` |",
        )
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        bold_index = note.preview.search("bold", "1.0", stopindex="end")
        link_index = note.preview.search("link", "1.0", stopindex="end")
        code_index = note.preview.search("value", "1.0", stopindex="end")

        self.assertTrue(bold_index)
        self.assertTrue(link_index)
        self.assertTrue(code_index)
        self.assertIn("md_b", note.preview.tag_names(bold_index))
        self.assertIn("md_code_inline", note.preview.tag_names(code_index))
        link_target_tags = [
            tag_name
            for tag_name, url in note._preview_link_targets.items()
            if url == "http://x.test"
        ]
        self.assertEqual(len(link_target_tags), 1)
        self.assertIn("md_link", note.preview.tag_names(link_index))
        self.assertIn(link_target_tags[0], note.preview.tag_names(link_index))

    def test_collapsed_header_preview_uses_task_checkbox_plain_text(self):
        note = self.note_a
        note.window.geometry("420x240+80+80")
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] Ship it\nBody")
        note.is_collapsed = True
        note.controls_visible = False
        note._apply_visual_state(resize_window=True)
        self.pump()

        self.assertEqual(note.title.cget("text"), "Ship it")
        self.assertEqual(note.title.cget("image"), str(note._task_status_images["unchecked"]))

    def test_markdown_details_section_starts_collapsed_and_toggles_without_editor_activation(self):
        note = self.note_a
        self._setup_only_mark_note_active(self.note_b)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>Plan</summary>\n\nBody line\n</details>")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        body_tag = str(section["body_tag"])
        summary_tag = str(section["summary_tag"])
        self.assertEqual(note.preview.tag_cget(body_tag, "elide"), "1")
        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)

        summary_range = note.preview.tag_nextrange(summary_tag, "1.0")
        bbox = note.preview.bbox(summary_range[0])
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        section = note._preview_details_sections["0"]
        body_tag = str(section["body_tag"])
        self.assertEqual(note.preview.tag_cget(body_tag, "elide"), "0")
        self.assertEqual(self.app.last_active_note_id, self.note_b.note_id)
        self.assertFalse(note.controls_visible)
        self.assertEqual(note.preview.winfo_manager(), "pack")

    def test_markdown_details_open_attribute_starts_expanded(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details open>\n<summary>Plan</summary>\n\nBody line\n</details>")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "0")

    def test_toggling_markdown_details_in_preview_preserves_scroll_position(self):
        note = self.note_a
        note.window.geometry("260x220+80+80")
        note.text.delete("1.0", "end")
        note.text.insert(
            "1.0",
            "\n\n".join(
                f"<details>\n<summary>Section {i}</summary>\n\nLine {i}\n</details>"
                for i in range(25)
            ),
        )
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        note.preview.yview_moveto(0.6)
        self.pump()
        top_index_before = note.preview.index("@0,0")
        needle, _, bbox = self._first_visible_preview_match(
            note,
            [f"▸ Section {i}" for i in range(25)],
        )
        section_key = needle.rsplit(" ", 1)[-1]
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self.assertEqual(note.preview.index("@0,0"), top_index_before)
        section = note._preview_details_sections[section_key]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "0")

    def test_clicking_task_checkbox_inside_expanded_details_preserves_expanded_state(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>Plan</summary>\n\n- [ ] item\n</details>")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        summary_range = note.preview.tag_nextrange(str(section["summary_tag"]), "1.0")
        bbox = note.preview.bbox(summary_range[0])
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "0")

        _checkbox_index, checkbox_bbox = self._first_visible_preview_task_image_bbox(note, status="unchecked")
        note.preview.event_generate("<ButtonPress-1>", x=checkbox_bbox[0] + 2, y=checkbox_bbox[1] + 2)
        self.pump()

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "0")
        self.assertEqual(note.preview.get("1.0", "end-1c"), "▾ Plan\n item")
        self.assertEqual(self._preview_task_image_entries(note, status="checked")[0][1], "2.0")

    def test_expanded_markdown_details_stays_expanded_after_raw_edit_outside_section(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>Plan</summary>\n\nBody line\n</details>\n\nTail")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        summary_range = note.preview.tag_nextrange(str(section["summary_tag"]), "1.0")
        bbox = note.preview.bbox(summary_range[0])
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self._setup_only_mark_note_active(note)
        note.text.focus_set()
        note.text.insert("end-1c", "!")
        self.pump()

        note.controls_visible = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "0")
        self.assertEqual(note.preview.get("1.0", "end-1c"), "▾ Plan\nBody line\n\n\n\nTail!")

    def test_expanded_markdown_details_stays_expanded_after_toolbar_style_edit_outside_section(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>Plan</summary>\n\nBody line\n</details>\n\nTail")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        summary_range = note.preview.tag_nextrange(str(section["summary_tag"]), "1.0")
        bbox = note.preview.bbox(summary_range[0])
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self._setup_only_mark_note_active(note)
        note.text.focus_set()
        start_index = note.text.search("Tail", "1.0", stopindex="end")
        end_index = note.text.index(f"{start_index}+4c")
        note.text.tag_remove("sel", "1.0", "end")
        note.text.tag_add("sel", start_index, end_index)
        note.text.mark_set("insert", end_index)
        note._toggle_bold()
        self.pump()

        note.controls_visible = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "0")
        self.assertEqual(note.preview.get("1.0", "end-1c"), "▾ Plan\nBody line\n\n\n\nTail")

    def test_markdown_details_state_resets_when_summary_identity_changes(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>Plan</summary>\n\nBody line\n</details>")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        summary_range = note.preview.tag_nextrange(str(section["summary_tag"]), "1.0")
        bbox = note.preview.bbox(summary_range[0])
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self._setup_only_mark_note_active(note)
        note.text.focus_set()
        note.text.delete("2.0", "2.end")
        note.text.insert("2.0", "<summary>Updated</summary>")
        self.pump()

        self._setup_only_enter_nonediting_preview(note)

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "1")
        self.assertEqual(note.preview.get("1.0", "end-1c"), "▸ Updated\nBody line")

    def test_markdown_details_state_resets_when_escape_hides_controls_before_modified(self):
        note = self.note_a
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "<details>\n<summary>Plan</summary>\n\nBody line\n</details>")
        self.pump()

        note.controls_visible = False
        note.is_collapsed = False
        note._apply_visual_state(resize_window=False)
        self.pump()

        section = note._preview_details_sections["0"]
        summary_range = note.preview.tag_nextrange(str(section["summary_tag"]), "1.0")
        bbox = note.preview.bbox(summary_range[0])
        self.assertIsNotNone(bbox)
        note.preview.event_generate("<Button-1>", x=bbox[0] + 2, y=bbox[1] + 2)
        self.pump()

        self._setup_only_mark_note_active(note)
        note.text.focus_set()
        note.text.delete("2.0", "2.end")
        note.text.insert("2.0", "<summary>Updated</summary>")
        self.assertEqual(note._hotkey_hide_controls(None), "break")
        self.pump()

        section = note._preview_details_sections["0"]
        self.assertEqual(note.preview.tag_cget(str(section["body_tag"]), "elide"), "1")
        self.assertEqual(note.preview.get("1.0", "end-1c"), "▸ Updated\nBody line")

    def test_markdown_toolbar_and_menu_expose_expected_actions(self):
        note = self.note_a
        self.assertEqual([button.cget("text") for button in note.title_buttons], [""] * len(note.title_buttons))
        for button in note.title_buttons:
            self.assertNotEqual(button.cget("image"), "")
        note.controls_visible = True
        note._apply_visual_state(resize_window=False)
        self.pump()
        for button in (
            note.btn_bold,
            note.btn_italic,
            note.btn_underline,
            note.btn_strikethrough,
            note.btn_link,
            note.btn_image,
            note.btn_color,
            note.btn_layer,
            note.btn_new,
            note.btn_close,
        ):
            self.assertEqual(button.winfo_width(), sticky_notes.TITLE_BUTTON_ICON_WIDTH_PX)
            self.assertEqual(button.winfo_height(), sticky_notes.TITLE_BUTTON_ICON_HEIGHT_PX)
        self.assertEqual(note._title_button_hints[note.btn_link], "Insert link (Ctrl+K)")
        self.assertEqual(note._title_button_hints[note.btn_image], "Insert image (Ctrl+Shift+I)")
        self.assertEqual(note._title_button_hints[note.btn_strikethrough], "Strikethrough (Ctrl+Shift+X)")

        menu_labels = [
            note._menu.entrycget(index, "label")
            for index in range(int(note._menu.index("end")) + 1)
            if note._menu.type(index) == "command"
        ]
        self.assertIn("Bold    Ctrl+B", menu_labels)
        self.assertIn("Italic    Ctrl+I", menu_labels)
        self.assertIn("Underline    Ctrl+U", menu_labels)
        self.assertIn("Strikethrough    Ctrl+Shift+X", menu_labels)
        self.assertIn("Link    Ctrl+K", menu_labels)
        self.assertIn("Image    Ctrl+Shift+I", menu_labels)
        self.assertIn("Clear formatting    Ctrl+0", menu_labels)
        self.assertIn("Import file...    Ctrl+O", menu_labels)
        self.assertIn("Export note...", menu_labels)
        self.assertIn("Export all notes...", menu_labels)
        self.assertIn("Restore backup copy...", menu_labels)

    def test_title_bar_buttons_keep_exact_geometry_after_theme_and_layer_refresh(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.show_controls()
        self.pump()

        note.cycle_theme()
        self.pump()
        note.toggle_layer()
        self.pump()

        for button in (
            note.btn_bold,
            note.btn_italic,
            note.btn_underline,
            note.btn_strikethrough,
            note.btn_link,
            note.btn_image,
            note.btn_color,
            note.btn_layer,
            note.btn_new,
            note.btn_close,
        ):
            self.assertEqual(button.cget("text"), "")
            self.assertNotEqual(button.cget("image"), "")
            self.assertEqual(button.winfo_width(), sticky_notes.TITLE_BUTTON_ICON_WIDTH_PX)
            self.assertEqual(button.winfo_height(), sticky_notes.TITLE_BUTTON_ICON_HEIGHT_PX)

    def test_title_bar_button_row_fits_without_clipping_at_min_width(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note._set_window_geometry(sticky_notes.MIN_WIDTH, sticky_notes.DEFAULT_HEIGHT, 80, 80)
        note.show_controls()
        self.pump()

        button_spans = []
        for button in note.title_buttons:
            self.assertEqual(button.cget("text"), "")
            self.assertNotEqual(button.cget("image"), "")
            self.assertEqual(button.winfo_width(), sticky_notes.TITLE_BUTTON_ICON_WIDTH_PX)
            self.assertEqual(button.winfo_height(), sticky_notes.TITLE_BUTTON_ICON_HEIGHT_PX)
            button_spans.append(
                (
                    int(button.winfo_rootx()),
                    int(button.winfo_rootx()) + int(button.winfo_width()),
                )
            )

        for previous, current in zip(button_spans, button_spans[1:]):
            self.assertLessEqual(previous[1], current[0])

        row_left = min(start for start, _end in button_spans)
        row_right = max(end for _start, end in button_spans)
        window_left = int(note.window.winfo_rootx())
        window_right = window_left + int(note.window.winfo_width())
        self.assertGreaterEqual(row_left, window_left)
        self.assertLessEqual(row_right, window_right)

    def test_title_bar_icon_row_stays_antialiased_and_optically_balanced(self):
        if sticky_notes.Image is None or sticky_notes.ImageDraw is None:
            self.skipTest("Pillow icon rendering is unavailable")

        text_icon_images = {
            "bold": sticky_notes._title_button_text_icon(
                "B",
                "#000000",
                font_paths=(sticky_notes.UI_SEMIBOLD_FONT_PATH, sticky_notes.UI_FONT_PATH),
            ),
            "italic": sticky_notes._title_button_text_icon(
                "I",
                "#000000",
                font_paths=(sticky_notes.UI_ITALIC_FONT_PATH, sticky_notes.UI_FONT_PATH),
            ),
            "underline": sticky_notes._title_button_text_icon(
                "U",
                "#000000",
                underline=True,
                font_paths=(sticky_notes.UI_SEMIBOLD_FONT_PATH, sticky_notes.UI_FONT_PATH),
            ),
            "strikethrough": sticky_notes._title_button_text_icon(
                "S",
                "#000000",
                strikethrough=True,
                font_paths=(sticky_notes.UI_SEMIBOLD_FONT_PATH, sticky_notes.UI_FONT_PATH),
            ),
        }
        icon_images = {
            "link": sticky_notes._link_icon("#000000"),
            "image": sticky_notes._image_icon("#000000"),
            "color": sticky_notes._color_icon("#000000"),
            "layer_up": sticky_notes._layer_icon("up", "#000000"),
            "layer_down": sticky_notes._layer_icon("down", "#000000"),
            "new": sticky_notes._new_note_icon("#000000"),
            "close": sticky_notes._close_icon("#000000"),
        }
        text_bbox_centers = []
        for name, image in text_icon_images.items():
            self.assertIsNotNone(image, name)
            unique_alpha, center_x, center_y = self._icon_alpha_stats(image)
            left, right, top, bottom = self._icon_bbox(image)
            self.assertGreater(len(unique_alpha), 8, name)
            text_bbox_centers.append(((left + right) / 2, (top + bottom) / 2))

        text_center_x = sum(center_x for center_x, _center_y in text_bbox_centers) / len(text_bbox_centers)
        text_center_y = sum(center_y for _center_x, center_y in text_bbox_centers) / len(text_bbox_centers)

        for name, image in icon_images.items():
            self.assertIsNotNone(image, name)
            unique_alpha, _center_x, _center_y = self._icon_alpha_stats(image)
            left, right, top, bottom = self._icon_bbox(image)
            bbox_center_x = (left + right) / 2
            bbox_center_y = (top + bottom) / 2
            self.assertGreater(len(unique_alpha), 8, name)
            self.assertLessEqual(abs(left - (sticky_notes.TITLE_BUTTON_ICON_WIDTH_PX - 1 - right)), 1, name)
            self.assertAlmostEqual(bbox_center_x, text_center_x, delta=0.8, msg=name)
            if name in {"layer_up", "layer_down", "new", "close"}:
                self.assertAlmostEqual(bbox_center_y, text_center_y, delta=1.0, msg=name)
            self.assertGreaterEqual(left, 5, name)
            self.assertLessEqual(right, 20, name)
            self.assertGreaterEqual(top, 2, name)
            self.assertLessEqual(bottom, 18, name)

    def test_note_theme_color_pairs_keep_readable_contrast(self):
        contrast_pairs = [
            ("text", "note_bg", 4.5),
            ("text_soft", "note_bg", 4.5),
            ("text_soft", "header", 4.5),
            ("button_fg", "button_bg", 4.5),
            ("button_fg_active", "button_bg_active", 4.5),
            ("selection_fg", "selection_bg", 4.5),
            ("text", "header", 4.5),
            ("text", "header_idle", 4.5),
        ]
        for theme in sticky_notes.NOTE_THEMES:
            for foreground_key, background_key, minimum_ratio in contrast_pairs:
                with self.subTest(theme=theme["name"], foreground=foreground_key, background=background_key):
                    ratio = _contrast_ratio(theme[foreground_key], theme[background_key])
                    self.assertGreaterEqual(ratio, minimum_ratio)

    def test_title_bar_vector_fallback_icons_are_visible_and_centered(self):
        if sticky_notes.Image is None or sticky_notes.ImageDraw is None:
            self.skipTest("Pillow icon rendering is unavailable")

        with patch.object(sticky_notes, "_title_button_text_icon", return_value=None):
            icons = {
                "new": sticky_notes._new_note_icon("#000000"),
                "link": sticky_notes._link_icon("#000000"),
                "image": sticky_notes._image_icon("#000000"),
                "color": sticky_notes._color_icon("#000000"),
                "layer_up": sticky_notes._layer_icon("up", "#000000"),
                "layer_down": sticky_notes._layer_icon("down", "#000000"),
                "close": sticky_notes._close_icon("#000000"),
            }

        for name, image in icons.items():
            self._assert_pil_icon_has_visible_shape(image, name)

    def test_task_status_fallback_icons_have_distinct_visible_states(self):
        if sticky_notes.Image is None or sticky_notes.ImageDraw is None:
            self.skipTest("Pillow icon rendering is unavailable")

        unchecked = sticky_notes._task_status_icon(False)
        checked = sticky_notes._task_status_icon(True)
        self.assertIsNotNone(unchecked)
        self.assertIsNotNone(checked)
        self.assertEqual(unchecked.size, (16, 16))
        self.assertEqual(checked.size, (16, 16))
        unchecked_colors = set(unchecked.convert("RGBA").getdata())
        checked_colors = set(checked.convert("RGBA").getdata())
        self.assertIn((255, 255, 255, 255), unchecked_colors)
        self.assertTrue(any(red < 80 and green > 120 and blue < 120 for red, green, blue, alpha in checked_colors if alpha))
        self.assertTrue(any(red > 230 and green > 230 and blue > 230 for red, green, blue, alpha in checked_colors if alpha))
        self.assertNotEqual(unchecked.tobytes(), checked.tobytes())

    def test_title_button_visual_falls_back_to_text_when_icon_missing(self):
        note = self.note_a
        note._title_button_images = {}

        note._configure_title_button_visual(note.btn_link, "link", "Link")
        self.pump()

        self.assertEqual(note.btn_link.cget("image"), "")
        self.assertEqual(note.btn_link.cget("text"), "Link")

    def test_collapsed_header_long_unbroken_text_is_ellipsized_to_fit(self):
        note = self.note_a
        note.window.geometry(f"{sticky_notes.MIN_WIDTH}x{sticky_notes.DEFAULT_HEIGHT}+80+80")
        source = "A" * 240
        note.text.delete("1.0", "end")
        note.text.insert("1.0", source)
        note.is_collapsed = True
        note.controls_visible = False
        note._apply_visual_state(resize_window=True)
        self.pump()

        title_text = note.title.cget("text")
        available_width = max(20, int(note.window.winfo_width()) - 16)
        self.assertTrue(title_text.endswith("..."))
        self.assertLess(len(title_text), len(source))
        self.assertLessEqual(note.title_font.measure(title_text), available_width)

    def test_min_size_display_geometry_keeps_visible_surfaces_inside_note(self):
        note = self.note_a
        note._set_window_geometry(sticky_notes.MIN_WIDTH, note._min_window_height(), 80, 80)
        note.show_controls()
        self.pump()

        self.assertEqual(note.button_bar.winfo_manager(), "pack")
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertFalse(note.preview.winfo_manager())
        self._assert_widget_rect_inside_window(note, note.header)
        self._assert_widget_rect_inside_window(note, note.button_bar)
        self._assert_widget_rect_inside_window(note, note.text)

        self._prepare_markdown_preview_note(note, "# Heading\n\nBody")
        note._set_window_geometry(sticky_notes.MIN_WIDTH, note._min_window_height(), 80, 80)
        self.pump()

        self.assertEqual(note.preview.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self._assert_widget_rect_inside_window(note, note.preview)

        note.is_collapsed = True
        note.controls_visible = False
        note._apply_visual_state(resize_window=True)
        self.pump()

        self.assertEqual(note.title.winfo_manager(), "pack")
        self.assertFalse(note.text.winfo_manager())
        self.assertFalse(note.preview.winfo_manager())
        self._assert_widget_rect_inside_window(note, note.header)
        self._assert_widget_rect_inside_window(note, note.title)

    def test_context_menu_dynamic_labels_follow_note_state(self):
        note = self.note_a
        note.is_collapsed = True
        note.layer_mode = "under"
        note.theme_id = 2

        note._refresh_context_menu_state()

        self.assertEqual(note._menu.entrycget(note._menu_indices["collapse"], "label"), "Expand note    Ctrl+M")
        self.assertEqual(note._menu.entrycget(note._menu_indices["layer"], "label"), "Layer: UNDER    Ctrl+L")
        self.assertEqual(note._menu.entrycget(note._menu_indices["color"], "label"), "Next color (R)    Ctrl+Shift+C")

    def test_title_bar_buttons_show_hover_hints(self):
        note = self.note_a
        note.controls_visible = True
        note._apply_visual_state(resize_window=False)
        self.pump()

        note._show_button_hint(note.btn_image, note._title_button_hints[note.btn_image])
        self.pump()
        self.assertIsNotNone(note._button_hint_window)
        self.assertIsNotNone(note._button_hint_label)
        self.assertEqual(note._button_hint_label.cget("text"), "Insert image (Ctrl+Shift+I)")

        note._hide_button_hint()
        self.pump()
        self.assertIsNone(note._button_hint_window)
        self.assertIsNone(note._button_hint_label)

    def test_automation_harness_keeps_every_real_tk_window_transparent(self):
        note = self.note_a
        note.controls_visible = True
        note._apply_visual_state(resize_window=False)
        self.pump()
        note._show_button_hint(note.btn_image, note._title_button_hints[note.btn_image])
        self.pump()

        self.assertEqual(float(self.app.root.attributes("-alpha")), 0.0)
        self.assertEqual(float(self.note_a.window.attributes("-alpha")), 0.0)
        self.assertEqual(float(self.note_b.window.attributes("-alpha")), 0.0)
        self.assertEqual(float(note._button_hint_window.attributes("-alpha")), 0.0)

    def test_link_and_image_buttons_insert_markdown_markup(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)

        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.tag_add("sel", "1.0", "1.5")
        note.btn_link.invoke()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)")

        note.text.delete("1.0", "end")
        note.text.mark_set("insert", "1.0")
        note.btn_image.invoke()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt text](path-or-url)")

    def test_import_hotkey_routes_to_app_import_prompt(self):
        note = self.note_a
        with patch.object(note.app, "prompt_import_from_file") as import_mock:
            result = note._hotkey_control_keypress(self._control_key_event(keysym="o", keycode=79))

        self.assertEqual(result, "break")
        import_mock.assert_called_once_with(parent_window=note.window)

    def test_note_import_prompt_uses_note_window_as_dialog_parent(self):
        note = self.note_a
        with patch.object(sticky_notes.filedialog, "askopenfilename", return_value="") as open_mock:
            note._import_file()

        self.assertIs(open_mock.call_args.kwargs["parent"], note.window)
        self.assertEqual(open_mock.call_args.kwargs["title"], "Import note or note set")

    def test_note_export_prompts_use_note_window_as_dialog_parent(self):
        note = self.note_a
        with patch.object(sticky_notes.filedialog, "asksaveasfilename", return_value="") as save_mock:
            note._export_note()
            note._export_all_notes()

        self.assertIs(save_mock.call_args_list[0].kwargs["parent"], note.window)
        self.assertIs(save_mock.call_args_list[1].kwargs["parent"], note.window)
        self.assertEqual(save_mock.call_args_list[0].kwargs["title"], "Export note")
        self.assertEqual(save_mock.call_args_list[1].kwargs["title"], "Export all notes")

    def test_note_restore_backup_without_backup_notifies_without_blocking(self):
        # The missing-backup path used to open a modal. It must now report through
        # the non-blocking channel, and the confirmation dialog must stay unreached
        # because there is nothing to confirm.
        note = self.note_a
        original_backup = note.app.backup_path
        with tempfile.TemporaryDirectory() as tmp_dir:
            try:
                note.app.backup_path = Path(tmp_dir) / "ghoststicky-missing-backup.json"
                self.assertFalse(note.app.backup_path.exists())
                with patch.object(sticky_notes.StickyApp, "_notify_user") as notify_mock:
                    note._restore_backup_copy()
            finally:
                note.app.backup_path = original_backup

        notify_mock.assert_called_once_with("restore-backup", sticky_notes.NO_BACKUP_COPY_MESSAGE)
        self.assertEqual(
            sticky_notes.NO_BACKUP_COPY_MESSAGE,
            "No backup copy is available yet.",
        )

    def test_note_restore_backup_confirmation_uses_note_window_as_dialog_parent(self):
        # The confirmation gate is deliberate and stays: it guards a destructive
        # replacement of the whole note set that the owner just asked for.
        note = self.note_a
        with tempfile.TemporaryDirectory() as tmp_dir:
            backup_path = Path(tmp_dir) / "present-backup.json"
            backup_path.write_text("{}", encoding="utf-8")
            original_backup = note.app.backup_path
            try:
                note.app.backup_path = backup_path
                with patch.object(
                    sticky_notes.messagebox, "askyesno", return_value=False
                ) as confirm_mock:
                    self.assertEqual(note.app.prompt_restore_backup_copy(parent_window=note.window), 0)
            finally:
                note.app.backup_path = original_backup

        self.assertIs(confirm_mock.call_args.kwargs["parent"], note.window)
        self.assertEqual(confirm_mock.call_args.args[0], "Restore backup copy")
        self.assertEqual(
            confirm_mock.call_args.args[1],
            "Replace the current note set with the saved backup copy?",
        )

    def test_bold_toggle_wraps_word_with_markdown_and_unwraps(self):
        note = self.note_a
        self._setup_only_mark_note_active(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha beta")
        note.text.mark_set("insert", "1.2")

        note._toggle_bold()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "**alpha** beta")

        note.text.mark_set("insert", "1.4")
        note._toggle_bold()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha beta")

    def test_italic_toggle_inside_bold_selection_preserves_bold_wrapper(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**hello**")
        note.text.tag_add("sel", "1.2", "1.7")

        note._toggle_italic()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "***hello***")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "hello")

    def test_italic_toggle_unwraps_underscore_italic_selection(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "_hello_")
        note.text.tag_add("sel", "1.1", "1.6")

        note._toggle_italic()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "hello")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "hello")

    def test_strikethrough_toggle_wraps_and_unwraps_selection(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.tag_add("sel", "1.0", "1.5")

        note._toggle_strikethrough()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "~~alpha~~")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alpha")

        note._toggle_strikethrough()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alpha")

    def test_strikethrough_shortcut_routes_through_control_key_fallback(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.tag_add("sel", "1.0", "1.5")

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="X", keycode=88, shift=True),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "~~alpha~~")

    def test_cursor_formatting_commands_use_markdown_word_boundaries(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        cases = (
            ("bold", note._toggle_bold, "**state-of-the-art** foo_bar"),
            ("link", note._insert_markdown_link, "[state-of-the-art](https://example.com) foo_bar"),
            ("image", note._insert_markdown_image_markup, "![state-of-the-art](path-or-url) foo_bar"),
        )

        for label, action, expected_text in cases:
            with self.subTest(label=label):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", "state-of-the-art foo_bar")
                note.text.mark_set("insert", "1.7")
                note.text.tag_remove("sel", "1.0", "end")

                action()
                self.pump()

                self.assertEqual(note.text.get("1.0", "end-1c"), expected_text)
                self.assertEqual(note.text.get("sel.first", "sel.last"), "state-of-the-art")

    def test_clear_formatting_cursor_uses_markdown_word_boundaries(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        cases = (
            ("wrapped", "**state-of-the-art** foo_bar"),
            ("link", "[state-of-the-art](https://example.com) foo_bar"),
        )

        for label, source_text in cases:
            with self.subTest(label=label):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", source_text)
                note.text.mark_set("insert", "1.11")
                note.text.tag_remove("sel", "1.0", "end")

                note._clear_formatting()
                self.pump()

                self.assertEqual(note.text.get("1.0", "end-1c"), "state-of-the-art foo_bar")
                self.assertEqual(note.text.get("sel.first", "sel.last"), "state-of-the-art")

    def test_bold_toggle_multiline_selection_preserves_list_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Task\n- item one\n- item two")
        note.text.tag_add("sel", "1.0", "3.end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "**Task**\n- **item one**\n- **item two**")

    def test_bold_toggle_multiline_task_list_selection_preserves_task_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] item one\n  - [x] item two")
        note.text.tag_add("sel", "1.0", "2.end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "- [ ] **item one**\n  - [x] **item two**")

    def test_bold_toggle_multiline_selection_unwraps_linewise_wrapped_block(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**Task**\n- **item one**\n- **item two**")
        note.text.tag_add("sel", "1.0", "3.end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "Task\n- item one\n- item two")

    def test_bold_toggle_multiline_plain_text_keeps_single_wrapper(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha\nbeta")
        note.text.tag_add("sel", "1.0", "2.end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "**alpha\nbeta**")

    def test_bold_toggle_cursor_inside_multiline_wrapper_unwraps_enclosing_block(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**line1\nline2**")
        note.text.mark_set("insert", "1.4")
        note.text.tag_remove("sel", "1.0", "end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "line1\nline2")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "line1")

    def test_bold_toggle_multiline_selection_preserves_blank_lines_between_blocks(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Task\n\n- item one")
        note.text.tag_add("sel", "1.0", "3.end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "**Task**\n\n- **item one**")

    def test_underline_toggle_multiline_selection_preserves_ordered_list_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Plan\n1. one\n2. two")
        note.text.tag_add("sel", "1.0", "3.end")

        note._toggle_underline()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "<u>Plan</u>\n1. <u>one</u>\n2. <u>two</u>")

    def test_clear_formatting_removes_linewise_wrapped_list_block(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**Task**\n- **item one**\n- **item two**")
        note.text.tag_add("sel", "1.0", "3.end")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "Task\n- item one\n- item two")

    def test_clear_formatting_removes_linewise_wrapped_task_list_block(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] **item one**\n  - [x] **item two**")
        note.text.tag_add("sel", "1.0", "2.end")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "- [ ] item one\n  - [x] item two")

    def test_clear_formatting_strips_markdown_link_and_keeps_label(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[alpha](https://example.com)")
        note.text.tag_add("sel", "1.1", "1.6")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha")

    def test_clear_formatting_strips_markdown_link_with_surrounding_text(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "x [alpha](https://example.com) y")
        note.text.tag_add("sel", "1.3", "1.8")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "x alpha y")

    def test_clear_formatting_strips_linewise_markdown_links(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[Task](https://example.com)\n- [item one](https://example.com)\n- [item two](https://example.com)")
        note.text.tag_add("sel", "1.0", "3.end")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "Task\n- item one\n- item two")

    def test_clear_formatting_strips_markdown_image_and_keeps_alt_text(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "![alt text](path-or-url)")
        note.text.tag_add("sel", "1.2", "1.10")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alt text")

    def test_clear_formatting_strips_underscore_italic(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "_alpha_")
        note.text.tag_add("sel", "1.1", "1.6")

        note._clear_formatting()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alpha")

    def test_clear_formatting_strips_strikethrough_wrappers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        cases = (
            ("~~alpha~~", "1.2", "1.7"),
            ("<del>alpha</del>", "1.5", "1.10"),
            ("<s>alpha</s>", "1.3", "1.8"),
        )

        for source_text, start_index, end_index in cases:
            with self.subTest(source_text=source_text):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", source_text)
                note.text.tag_add("sel", start_index, end_index)

                note._clear_formatting()
                self.pump()

                self.assertEqual(note.text.get("1.0", "end-1c"), "alpha")
                self.assertEqual(note.text.get("sel.first", "sel.last"), "alpha")

    def test_bold_toggle_multiline_selection_preserves_heading_and_quote_prefixes(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Task\n# Heading\n> quote")
        note.text.tag_add("sel", "1.0", "3.end")

        note._toggle_bold()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "**Task**\n# **Heading**\n> **quote**")

    def test_italic_toggle_multiline_selection_preserves_list_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Task\n- item one\n- item two")
        note.text.tag_add("sel", "1.0", "3.end")

        note._toggle_italic()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "*Task*\n- *item one*\n- *item two*")

    def test_link_command_wraps_selection_with_markdown_link(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.tag_add("sel", "1.0", "1.5")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)")

    def test_link_and_image_commands_escape_markdown_label_delimiters(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        cases = (
            (note._insert_markdown_link, "[foo\\]bar\\\\baz](https://example.com)"),
            (note._insert_markdown_image_markup, "![foo\\]bar\\\\baz](path-or-url)"),
        )

        for action, expected_text in cases:
            with self.subTest(expected_text=expected_text):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", r"foo]bar\baz")
                note.text.tag_add("sel", "1.0", "1.end")

                action()
                self.pump()

                self.assertEqual(note.text.get("1.0", "end-1c"), expected_text)

    def test_link_command_multiline_selection_preserves_list_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Task\n- item one\n- item two")
        note.text.tag_add("sel", "1.0", "3.end")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(
            note.text.get("1.0", "end-1c"),
            "[Task](https://example.com)\n- [item one](https://example.com)\n- [item two](https://example.com)",
        )

    def test_link_command_multiline_task_list_selection_preserves_task_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [ ] item one\n  - [x] item two")
        note.text.tag_add("sel", "1.0", "2.end")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(
            note.text.get("1.0", "end-1c"),
            "- [ ] [item one](https://example.com)\n  - [x] [item two](https://example.com)",
        )

    def test_link_command_multiline_plain_selection_wraps_each_line(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha\nbeta")
        note.text.tag_add("sel", "1.0", "2.end")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)\n[beta](https://example.com)")

    def test_image_command_multiline_selection_preserves_list_markers(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Task\n- item one\n- item two")
        note.text.tag_add("sel", "1.0", "3.end")

        note._insert_markdown_image_markup()
        self.pump()

        self.assertEqual(
            note.text.get("1.0", "end-1c"),
            "![Task](path-or-url)\n- ![item one](path-or-url)\n- ![item two](path-or-url)",
        )

    def test_link_command_replaces_whitespace_selection_with_placeholder(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha   beta")
        note.text.tag_add("sel", "1.5", "1.8")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha[link text](https://example.com)beta")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "link text")

    def test_image_command_replaces_whitespace_selection_with_placeholder(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha   beta")
        note.text.tag_add("sel", "1.5", "1.8")

        note._insert_markdown_image_markup()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha![alt text](path-or-url)beta")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alt text")

    def test_link_command_inside_existing_markdown_link_inserts_placeholder_after_construct(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[alpha](https://example.com)")
        note.text.mark_set("insert", "1.17")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)[link text](https://example.com)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "link text")

    def test_image_command_inside_existing_markdown_image_inserts_placeholder_after_construct(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "![alt](path-or-url)")
        note.text.mark_set("insert", "1.9")

        note._insert_markdown_image_markup()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt](path-or-url)![alt text](path-or-url)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alt text")

    def test_link_command_selection_inside_existing_markdown_link_inserts_placeholder_after_construct(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[alpha](https://example.com)")
        note.text.tag_add("sel", "1.1", "1.6")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)[link text](https://example.com)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "link text")

    def test_image_command_selection_inside_existing_markdown_link_inserts_placeholder_after_construct(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[alpha](https://example.com)")
        note.text.tag_add("sel", "1.1", "1.6")

        note._insert_markdown_image_markup()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)![alt text](path-or-url)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alt text")

    def test_link_command_selection_inside_existing_markdown_image_inserts_placeholder_after_construct(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "![alt](path-or-url)")
        note.text.tag_add("sel", "1.2", "1.5")

        note._insert_markdown_link()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt](path-or-url)[link text](https://example.com)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "link text")

    def test_image_command_selection_inside_existing_markdown_image_inserts_placeholder_after_construct(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "![alt](path-or-url)")
        note.text.tag_add("sel", "1.2", "1.5")

        note._insert_markdown_image_markup()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt](path-or-url)![alt text](path-or-url)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alt text")

    def test_markdown_word_navigation_skips_wrapper_punctuation(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**alpha** beta")
        note.text.mark_set("insert", "1.0")

        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.2")

        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.10")

        note._hotkey_word_left(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.2")

    def test_markdown_word_selection_expands_across_words_without_wrapper_stops(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**alpha** beta")
        note.text.mark_set("insert", "1.2")
        note.text.mark_set("anchor", "1.2")

        note._hotkey_select_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("sel.first"), "1.2")
        self.assertEqual(note.text.index("sel.last"), "1.7")

        note._hotkey_select_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("sel.first"), "1.2")
        self.assertEqual(note.text.index("sel.last"), "1.14")

    def test_word_navigation_jumps_from_keyboard_selection_active_edge(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        cases = (
            ("forward selection Ctrl+Right", "1.6", "1.10", note._hotkey_word_right, "1.11"),
            ("forward selection Ctrl+Left", "1.6", "1.10", note._hotkey_word_left, "1.6"),
            ("reverse selection Ctrl+Right", "1.10", "1.6", note._hotkey_word_right, "1.11"),
            ("reverse selection Ctrl+Left", "1.10", "1.6", note._hotkey_word_left, "1.0"),
        )

        for label, anchor_index, insert_index, hotkey, expected_index in cases:
            with self.subTest(label=label):
                note.text.delete("1.0", "end")
                note.text.insert("1.0", "alpha beta gamma")
                note.text.tag_remove("sel", "1.0", "end")
                note.text.tag_add("sel", "1.6", "1.10")
                note.text.mark_set("anchor", anchor_index)
                note.text.mark_set("insert", insert_index)

                result = hotkey(SimpleNamespace())
                self.pump()

                self.assertEqual(result, "break")
                self.assertEqual(note.text.index("insert"), expected_index)
                self.assertFalse(note.text.tag_ranges("sel"))

    def test_word_navigation_jumps_from_mouse_selected_word_active_edge(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "state-of-the-art foo_bar gamma")
        self.pump()

        bbox = note.text.bbox("1.7")
        self.assertIsNotNone(bbox)
        self.assertEqual(
            note._on_text_double_click(SimpleNamespace(x=bbox[0] + 2, y=bbox[1] + max(1, bbox[3] // 2))),
            "break",
        )
        self.pump()
        self.assertEqual(note.text.get("sel.first", "sel.last"), "state-of-the-art")

        right_result = note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(right_result, "break")
        self.assertEqual(note.text.index("insert"), "1.17")
        self.assertFalse(note.text.tag_ranges("sel"))

    def test_text_double_click_selection_uses_markdown_word_boundaries(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "state-of-the-art foo_bar **alpha**")
        self.pump()
        self.assertIn("_on_text_double_click", note.text.bind("<Double-Button-1>"))

        bbox = note.text.bbox("1.7")
        self.assertIsNotNone(bbox)
        self.assertEqual(
            note._on_text_double_click(SimpleNamespace(x=bbox[0] + 2, y=bbox[1] + max(1, bbox[3] // 2))),
            "break",
        )
        self.pump()
        self.assertEqual(note.text.index("sel.first"), "1.0")
        self.assertEqual(note.text.index("sel.last"), "1.16")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "state-of-the-art")

        bbox = note.text.bbox("1.22")
        self.assertIsNotNone(bbox)
        self.assertEqual(
            note._on_text_double_click(SimpleNamespace(x=bbox[0] + 2, y=bbox[1] + max(1, bbox[3] // 2))),
            "break",
        )
        self.pump()
        self.assertEqual(note.text.get("sel.first", "sel.last"), "foo_bar")

        bbox = note.text.bbox("1.31")
        self.assertIsNotNone(bbox)
        self.assertEqual(
            note._on_text_double_click(SimpleNamespace(x=bbox[0] + 2, y=bbox[1] + max(1, bbox[3] // 2))),
            "break",
        )
        self.pump()
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alpha")

    def test_markdown_word_navigation_keeps_hyphenated_and_underscored_words_intact(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "state-of-the-art foo_bar don't-stop")
        note.text.mark_set("insert", "1.0")

        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.17")

        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.25")

        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.35")

    def test_markdown_home_jumps_to_content_then_true_line_start(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "  - [ ] task")
        note.text.mark_set("insert", "1.end")

        first_result = note._hotkey_home(SimpleNamespace())
        self.pump()
        self.assertEqual(first_result, "break")
        self.assertEqual(note.text.index("insert"), "1.8")

        second_result = note._hotkey_home(SimpleNamespace())
        self.pump()
        self.assertEqual(second_result, "break")
        self.assertEqual(note.text.index("insert"), "1.0")

    def test_markdown_shift_home_selects_to_content_then_line_start(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "> 1. [x] done")
        note.text.mark_set("insert", "1.end")
        note.text.mark_set("anchor", "1.end")

        first_result = note._hotkey_select_home(SimpleNamespace())
        self.pump()
        self.assertEqual(first_result, "break")
        self.assertEqual(note.text.index("sel.first"), "1.9")
        self.assertEqual(note.text.index("sel.last"), "1.13")

        note.text.mark_set("insert", "1.9")
        note.text.mark_set("anchor", "1.13")
        second_result = note._hotkey_select_home(SimpleNamespace())
        self.pump()
        self.assertEqual(second_result, "break")
        self.assertEqual(note.text.index("sel.first"), "1.0")
        self.assertEqual(note.text.index("sel.last"), "1.13")

    def test_document_edge_shortcuts_select_from_caret_to_note_start(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "first line\nsecond line")
        note.text.mark_set("insert", "2.6")
        note.text.mark_set("anchor", "2.6")

        self._assert_text_binding_routes_to(note, "<Control-Shift-Home>", "_hotkey_select_document_start")
        result = note._hotkey_select_document_start(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.index("insert"), "1.0")
        self.assertEqual(note.text.index("sel.first"), "1.0")
        self.assertEqual(note.text.index("sel.last"), "2.6")

    def test_document_edge_shortcuts_move_to_start_and_clear_selection(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "first line\nsecond line")
        note.text.tag_add("sel", "1.0", "1.5")
        note.text.mark_set("insert", "1.5")

        self._assert_text_binding_routes_to(note, "<Control-Home>", "_hotkey_document_start")
        result = note._hotkey_document_start(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.index("insert"), "1.0")
        self.assertFalse(note.text.tag_ranges("sel"))

    def test_document_edge_shortcuts_select_to_note_end_and_clear_selection(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "first line\nsecond line")
        note.text.mark_set("insert", "1.3")
        note.text.mark_set("anchor", "1.3")

        self._assert_text_binding_routes_to(note, "<Control-Shift-End>", "_hotkey_select_document_end")
        select_result = note._hotkey_select_document_end(SimpleNamespace())
        self.pump()

        self.assertEqual(select_result, "break")
        self.assertEqual(note.text.index("insert"), "2.11")
        self.assertEqual(note.text.index("sel.first"), "1.3")
        self.assertEqual(note.text.index("sel.last"), "2.11")

        self._assert_text_binding_routes_to(note, "<Control-End>", "_hotkey_document_end")
        move_result = note._hotkey_document_end(SimpleNamespace())
        self.pump()

        self.assertEqual(move_result, "break")
        self.assertEqual(note.text.index("insert"), "2.11")
        self.assertFalse(note.text.tag_ranges("sel"))

    def test_word_arrow_shortcuts_dispatch_through_text_binding(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "**alpha** beta")
        note.text.mark_set("insert", "1.0")

        self._assert_text_binding_routes_to(note, "<Control-Right>", "_hotkey_word_right")
        self._assert_text_binding_routes_to(note, "<Control-Left>", "_hotkey_word_left")
        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.2")

        note._hotkey_word_right(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.10")

        note._hotkey_word_left(SimpleNamespace())
        self.pump()
        self.assertEqual(note.text.index("insert"), "1.2")

    def test_word_shortcuts_route_through_control_keycode_fallback(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha beta")
        note.text.mark_set("insert", "1.0")

        move_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Unmapped", keycode=39, widget=note.text),
        )
        self.pump()
        self.assertEqual(move_result, "break")
        self.assertEqual(note.text.index("insert"), "1.6")

        select_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Unmapped", keycode=36, shift=True, widget=note.text),
        )
        self.pump()
        self.assertEqual(select_result, "break")
        self.assertEqual(note.text.index("sel.first"), "1.0")
        self.assertEqual(note.text.index("sel.last"), "1.6")

    def test_keypad_text_navigation_shortcuts_route_through_control_fallback(self):
        self.assertEqual(sticky_notes.StickyNoteWindow._text_control_action_for_keypress("KP_Left", 0), "word_left")
        self.assertEqual(sticky_notes.StickyNoteWindow._text_control_action_for_keypress("KP_Right", 0), "word_right")
        self.assertEqual(
            sticky_notes.StickyNoteWindow._text_control_action_for_keypress("KP_Home", 0, 0x0001),
            "select_document_start",
        )
        self.assertEqual(
            sticky_notes.StickyNoteWindow._text_control_action_for_keypress("KP_End", 0, 0x0001),
            "select_document_end",
        )

    def test_word_delete_shortcuts_delete_to_navigation_boundaries(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha beta gamma")
        note.text.mark_set("insert", "1.6")

        self._assert_text_binding_routes_to(note, "<Control-Delete>", "_hotkey_delete_word_forward")
        self._assert_text_binding_routes_to(note, "<Control-BackSpace>", "_hotkey_delete_word_backward")
        result = note._hotkey_delete_word_forward(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha gamma")
        self.assertEqual(note.text.index("insert"), "1.6")

        note.text.mark_set("insert", "1.end")
        result = note._hotkey_delete_word_backward(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha ")
        self.assertEqual(note.text.index("insert"), "1.6")

    def test_word_delete_shortcuts_delete_explicit_selection_first(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha beta gamma")
        note.text.tag_add("sel", "1.6", "1.10")
        note.text.mark_set("insert", "1.10")

        result = note._hotkey_delete_word_forward(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha  gamma")
        self.assertEqual(note.text.index("insert"), "1.6")
        self.assertFalse(note.text.tag_ranges("sel"))

    def test_resize_uses_hidden_edges_and_corners_without_visible_grips(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.show_controls()
        self.pump()
        self.assertEqual(note.resize_grips, {})

        root_x = note.window.winfo_rootx()
        root_y = note.window.winfo_rooty()
        width = note.window.winfo_width()
        height = note.window.winfo_height()

        self.assertEqual(note._resize_edge_for_root_position(root_x + 2, root_y + height // 2), "w")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width - 2, root_y + height // 2), "e")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width // 2, root_y + 2), "n")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width // 2, root_y + height - 2), "s")
        self.assertEqual(note._resize_edge_for_root_position(root_x + 2, root_y + 2), "nw")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width - 2, root_y + 2), "ne")
        self.assertEqual(note._resize_edge_for_root_position(root_x + 2, root_y + height - 2), "sw")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width - 2, root_y + height - 2), "se")

        start_event = SimpleNamespace(x_root=root_x + width - 2, y_root=root_y + height - 2)
        self.assertEqual(note._on_resize_edge_press(start_event), "break")
        self.assertEqual(note.resize_origin[-1], "se")
        self.assertEqual(
            note._resize_motion(SimpleNamespace(x_root=start_event.x_root + 40, y_root=start_event.y_root + 30)),
            "break",
        )
        self.pump()
        self.assertGreaterEqual(note.window.winfo_width(), width + 35)
        self.assertGreaterEqual(note.window.winfo_height(), height + 25)
        self.assertEqual(note._resize_stop(SimpleNamespace()), "break")

    def test_northwest_corner_resize_preserves_opposite_edges_at_minimum_size(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.show_controls()
        self.pump()

        root_x = note.window.winfo_rootx()
        root_y = note.window.winfo_rooty()
        width = note.window.winfo_width()
        height = note.window.winfo_height()
        x = note.window.winfo_x()
        y = note.window.winfo_y()
        min_height = note._min_window_height()

        start_event = SimpleNamespace(x_root=root_x + 2, y_root=root_y + 2)
        self.assertEqual(note._on_resize_edge_press(start_event), "break")
        self.assertEqual(note.resize_origin[-1], "nw")
        self.assertEqual(
            note._resize_motion(
                SimpleNamespace(
                    x_root=start_event.x_root + width,
                    y_root=start_event.y_root + height,
                )
            ),
            "break",
        )
        self.pump()

        self.assertEqual(note.window.winfo_width(), sticky_notes.MIN_WIDTH)
        self.assertEqual(note.window.winfo_height(), min_height)
        self.assertEqual(note.window.winfo_x(), x + (width - sticky_notes.MIN_WIDTH))
        self.assertEqual(note.window.winfo_y(), y + (height - min_height))
        self.assertEqual(note._resize_stop(SimpleNamespace()), "break")

    def test_resize_edges_follow_note_state(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.show_controls()
        self.pump()

        root_x = note.window.winfo_rootx()
        root_y = note.window.winfo_rooty()
        width = note.window.winfo_width()
        height = note.window.winfo_height()
        note.hide_controls()
        self.pump()
        self.assertIsNone(note._resize_edge_for_root_position(root_x + width - 2, root_y + height // 2))
        self.assertIsNone(note._resize_edge_for_root_position(root_x + width - 2, root_y + height - 2))

        note.toggle_collapsed()
        self.pump()
        root_x = note.window.winfo_rootx()
        root_y = note.window.winfo_rooty()
        width = note.window.winfo_width()
        height = note.window.winfo_height()
        self.assertEqual(note._resize_edge_for_root_position(root_x + 2, root_y + height // 2), "w")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width - 2, root_y + height // 2), "e")
        self.assertEqual(note._resize_edge_for_root_position(root_x + 2, root_y + 2), "w")
        self.assertEqual(note._resize_edge_for_root_position(root_x + width - 2, root_y + height - 2), "e")
        self.assertIsNone(note._resize_edge_for_root_position(root_x + width // 2, root_y + height - 2))

    def test_draggable_header_and_title_keep_move_cursor_when_not_on_resize_edge(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.show_controls()
        self.pump()

        self.assertEqual(note.header.cget("cursor"), "fleur")
        self.assertEqual(note.title.cget("cursor"), "fleur")
        center_event = SimpleNamespace(
            widget=note.header,
            x=max(10, note.header.winfo_width() // 2),
            y=max(8, note.header.winfo_height() // 2),
        )
        note._on_resize_edge_motion(center_event)
        self.assertEqual(note.header.cget("cursor"), "fleur")

        top_edge_event = SimpleNamespace(widget=note.header, x=note.header.winfo_width() // 2, y=1)
        note._on_resize_edge_motion(top_edge_event)
        self.assertEqual(note.header.cget("cursor"), "size_ns")
        note._on_resize_edge_leave(top_edge_event)
        self.assertEqual(note.header.cget("cursor"), "fleur")

        corner_event = SimpleNamespace(widget=note.header, x=1, y=1)
        note._on_resize_edge_motion(corner_event)
        self.assertEqual(note.header.cget("cursor"), "size_nw_se")
        note._on_resize_edge_leave(corner_event)
        self.assertEqual(note.header.cget("cursor"), "fleur")

    def test_text_control_delete_fallback_ignores_preview_focus(self):
        note = self.note_a
        self._prepare_markdown_preview_note(note, "# Heading\n\nalpha beta")
        note.text.mark_set("insert", "3.6")

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Delete", keycode=46, widget=note.preview),
        )
        self.pump()

        self.assertIsNone(result)
        self.assertEqual(note.text.get("1.0", "end-1c"), "# Heading\n\nalpha beta")
        self.assertEqual(note.preview.winfo_manager(), "pack")

    def test_return_continues_unordered_markdown_list(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- first item")
        note.text.mark_set("insert", "1.end")

        result = note._hotkey_return(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "- first item\n- ")

    def test_return_exits_empty_markdown_list_item(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- first item\n- ")
        note.text.mark_set("insert", "2.end")

        result = note._hotkey_return(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "- first item\n")

    def test_return_continues_ordered_markdown_list_with_incremented_number(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "1. first item")
        note.text.mark_set("insert", "1.end")

        result = note._hotkey_return(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "1. first item\n2. ")

    def test_return_continues_task_list_with_unchecked_marker(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- [x] done")
        note.text.mark_set("insert", "1.end")

        result = note._hotkey_return(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "- [x] done\n- [ ] ")

    def test_return_continues_nested_ordered_task_list_with_incremented_number(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "  3. [x] done")
        note.text.mark_set("insert", "1.end")

        result = note._hotkey_return(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "  3. [x] done\n  4. [ ] ")

    def test_return_exits_empty_nested_ordered_task_list_item(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "1. parent\n  2. [ ] ")
        note.text.mark_set("insert", "2.end")

        result = note._hotkey_return(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "1. parent\n")

    def test_tab_indents_selected_markdown_list_lines(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- item one\n- item two")
        note.text.tag_add("sel", "1.0", "2.end")

        result = note._hotkey_tab(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "  - item one\n  - item two")

    def test_tab_inside_fenced_code_selection_uses_plain_text_behavior(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        source = "```python\n- not a list\nprint('x')\n```"
        note.text.delete("1.0", "end")
        note.text.insert("1.0", source)
        note.text.tag_add("sel", "2.0", "3.end")

        result = note._hotkey_tab(SimpleNamespace())
        self.pump()

        self.assertIsNone(result)
        self.assertEqual(note.text.get("1.0", "end-1c"), source)

    def test_shift_tab_outdents_selected_markdown_list_lines(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "  - item one\n  - item two")
        note.text.tag_add("sel", "1.0", "2.end")

        result = note._hotkey_shift_tab(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "- item one\n- item two")

    def test_tab_indents_blockquoted_markdown_list_selection_after_quote_prefix(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "> - item one\n> - item two")
        note.text.tag_add("sel", "1.0", "2.end")

        result = note._hotkey_tab(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), ">   - item one\n>   - item two")

    def test_shift_tab_outdents_blockquoted_markdown_list_selection_after_quote_prefix(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", ">   - item one\n>   - item two")
        note.text.tag_add("sel", "1.0", "2.end")

        result = note._hotkey_shift_tab(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "> - item one\n> - item two")

    def test_tab_indents_current_markdown_list_line_without_selection(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- item")
        note.text.mark_set("insert", "1.2")

        result = note._hotkey_tab(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "  - item")
        self.assertEqual(note.text.index("insert"), "1.4")

    def test_tab_leaves_plain_text_line_to_default_text_behavior(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "plain text")
        note.text.mark_set("insert", "1.3")

        result = note._hotkey_tab(SimpleNamespace())
        self.pump()

        self.assertIsNone(result)
        self.assertEqual(note.text.get("1.0", "end-1c"), "plain text")
        self.assertEqual(note.text.index("insert"), "1.3")

    def test_backspace_on_empty_markdown_list_item_exits_list_cleanly(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- ")
        note.text.mark_set("insert", "1.end")

        result = note._hotkey_backspace(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "")
        self.assertEqual(note.text.index("insert"), "1.0")

    def test_backspace_at_start_of_indented_list_item_outdents_one_level(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "  - item")
        note.text.mark_set("insert", "1.2")

        result = note._hotkey_backspace(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "- item")
        self.assertEqual(note.text.index("insert"), "1.0")

    def test_backspace_outdents_blockquoted_markdown_list_line_structurally(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", ">   - item")
        note.text.mark_set("insert", "1.4")

        result = note._hotkey_backspace(SimpleNamespace())
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "> - item")
        self.assertEqual(note.text.index("insert"), "1.2")

    def test_control_shortcuts_insert_link_and_image_markup(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)

        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.tag_add("sel", "1.0", "1.5")

        link_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="k", keycode=75),
        )
        self.pump()

        self.assertEqual(link_result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)")

        note.text.delete("1.0", "end")
        note.text.mark_set("insert", "1.0")
        image_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="I", keycode=73, shift=True),
        )
        self.pump()

        self.assertEqual(image_result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt text](path-or-url)")

    def test_global_control_shift_i_routes_image_insertion_to_active_note(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        self.app.root.focus_set()
        self.pump(6)

        result = self.app._global_control_keypress(
            self._control_key_event(keysym="I", keycode=73, shift=True),
        )
        self.pump(6)

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![alt text](path-or-url)")
        self.assertTrue(note.controls_visible)
        self.assertEqual(note.text.winfo_manager(), "pack")
        self.assertIs(self.app.root.focus_get(), note.text)

    def test_edit_undo_and_redo_use_shared_text_change_side_effects_once(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.edit_reset()
        note.text.edit_modified(False)
        note.text.insert("end", " beta")
        self.pump()

        with patch.object(note.app, "schedule_save") as save_mock:
            note._edit_undo()
            self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha")
        save_mock.assert_called_once_with()

        with patch.object(note.app, "schedule_save") as save_mock:
            note._edit_redo()
            self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "alpha beta")
        save_mock.assert_called_once_with()

    def test_bold_toggle_undo_restores_original_text_in_one_step(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "hello world")
        note.text.edit_reset()
        note.text.edit_modified(False)
        note.text.tag_add("sel", "1.0", "1.5")
        note.text.mark_set("insert", "1.5")

        note._toggle_bold()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "**hello** world")

        note.text.edit_undo()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "hello world")

    def test_effect_log_catches_user_command_undo_and_attachment_drift(self):
        note = self.note_a
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            self._setup_only_focus_note_text(note)
            note.text.delete("1.0", "end")
            note.text.insert("1.0", "hello world")
            note.text.edit_reset()
            note.text.edit_modified(False)
            note.text.tag_add("sel", "1.0", "1.5")
            note.text.mark_set("insert", "1.5")
            effect_log = NoteEffectLog(note)

            note._toggle_bold()
            self.pump()
            effect_log.capture_after()

            self.assertEqual(note.text.get("1.0", "end-1c"), "**hello** world")
            effect_log.assert_no_new_attachments(self)
            effect_log.assert_undo_restores_text(self)

    def test_clear_formatting_undo_restores_nested_wrappers_in_one_step(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "***hello*** world")
        note.text.edit_reset()
        note.text.edit_modified(False)
        note.text.tag_add("sel", "1.3", "1.8")
        note.text.mark_set("insert", "1.8")

        note._clear_formatting()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "hello world")

        note.text.edit_undo()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "***hello*** world")

    def test_list_continuation_clear_empty_marker_undo_restores_in_one_step(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- item\n- ")
        note.text.edit_reset()
        note.text.edit_modified(False)
        note.text.mark_set("insert", "2.2")

        note._insert_newline_or_continue_list()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "- item\n")

        note.text.edit_undo()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "- item\n- ")

    def test_indent_selected_lines_undo_restores_in_one_step(self):
        note = self.note_a
        self._setup_only_focus_note_text(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "- alpha\n- beta")
        note.text.edit_reset()
        note.text.edit_modified(False)
        note.text.tag_add("sel", "1.0", "2.end")

        note._indent_selected_lines()
        self.pump()
        self.assertEqual(note.text.get("1.0", "end-1c"), "  - alpha\n  - beta")

        note.text.edit_undo()
        self.pump()

        self.assertEqual(note.text.get("1.0", "end-1c"), "- alpha\n- beta")

    def test_shifted_control_i_maps_to_image_shortcut(self):
        self.assertEqual(
            sticky_notes.StickyNoteWindow._shortcut_action_for_keypress("Cyrillic_i", 73, 0x0001),
            "image",
        )

    def test_non_latin_control_v_pastes_into_active_note(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("paste-check")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Cyrillic_em", keycode=86),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "paste-check")

    def test_altgr_like_control_alt_v_does_not_paste(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("paste-check")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(
                keysym="EuroSign",
                keycode=86,
                widget=note.text,
                state=sticky_notes.CONTROL_STATE_MASK | sticky_notes.ALT_STATE_MASK,
            ),
        )
        self.pump()

        self.assertIsNone(result)
        self.assertEqual(note.text.get("1.0", "end-1c"), "")
        self.assertIsNone(
            sticky_notes.StickyNoteWindow._text_control_action_for_keypress(
                "Left",
                37,
                sticky_notes.CONTROL_STATE_MASK | sticky_notes.ALT_STATE_MASK,
            ),
        )

    def test_control_v_pastes_standalone_url_as_markdown_link(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("https://example.com/docs")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="v", keycode=86),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[docs](https://example.com/docs)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "docs")

    def test_control_v_pastes_protocol_uri_as_markdown_link(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        cases = {
            "mailto:person@example.com": "[person@example.com](mailto:person@example.com)",
            "tel:+15551234567": "[+15551234567](tel:+15551234567)",
            "ftp://example.com/pub/file.txt": "[file.txt](ftp://example.com/pub/file.txt)",
        }

        for clipboard_text, expected_text in cases.items():
            with self.subTest(clipboard_text=clipboard_text):
                note.text.delete("1.0", "end")
                self.app.root.clipboard_clear()
                self.app.root.clipboard_append(clipboard_text)
                self.pump()

                result = note._hotkey_control_keypress(
                    self._control_key_event(keysym="v", keycode=86),
                )
                self.pump()

                self.assertEqual(result, "break")
                self.assertEqual(note.text.get("1.0", "end-1c"), expected_text)

    def test_control_v_wraps_explicit_selection_with_pasted_url(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha")
        note.text.tag_add("sel", "1.0", "1.5")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("https://example.com/docs")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="v", keycode=86),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com/docs)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "alpha")

    def test_control_v_pastes_standalone_image_url_as_markdown_image(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("https://example.com/assets/cat.png")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="v", keycode=86),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![cat](https://example.com/assets/cat.png)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "cat")

    def test_control_v_selection_inside_existing_markdown_link_inserts_after_construct(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "[alpha](https://example.com)")
        note.text.tag_add("sel", "1.1", "1.6")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("https://example.com/docs")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="v", keycode=86),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "[alpha](https://example.com)[docs](https://example.com/docs)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "docs")

    def test_control_v_cursor_inside_existing_markdown_image_inserts_after_construct(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "![alpha](C:/Temp/cat.png)")
        note.text.mark_set("insert", "1.3")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("https://example.com/docs")
        self.pump()

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="v", keycode=86),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![alpha](C:/Temp/cat.png)[docs](https://example.com/docs)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "docs")

    def test_control_v_pastes_clipboard_file_list_as_markdown_snippets(self):
        if sticky_notes.ImageGrab is None:
            self.skipTest("Pillow clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")

        with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=[r"C:\Temp\cat.png", r"C:\Temp\readme.txt"]):
            result = note._hotkey_control_keypress(
                self._control_key_event(keysym="v", keycode=86),
            )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![cat](C:/Temp/cat.png)\n[readme.txt](C:/Temp/readme.txt)")

    def test_control_v_pastes_clipboard_bitmap_as_attachment_image(self):
        if sticky_notes.Image is None or sticky_notes.ImageGrab is None:
            self.skipTest("Pillow clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        clipboard_image = sticky_notes.Image.new("RGB", (1, 1), (255, 0, 0))

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)

            with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=clipboard_image):
                result = note._hotkey_control_keypress(
                    self._control_key_event(keysym="v", keycode=86),
                )
            self.pump()

            self.assertEqual(result, "break")
            pasted = note.text.get("1.0", "end-1c")
            self.assertRegex(pasted, r"^!\[(pasted-image-[^\]]+)\]\(attachments/\1\.png\)$")
            self.assertFalse(pasted.startswith("![pasted-image](data:image/"))
            selected_text = note.text.get("sel.first", "sel.last")
            self.assertTrue(selected_text.startswith("pasted-image-"))
            self.assertEqual(len(list(self.app.attachments_dir.glob("pasted-image-*.png"))), 1)

    def test_repeated_clipboard_bitmap_paste_reuses_one_attachment_file(self):
        if sticky_notes.Image is None or sticky_notes.ImageGrab is None:
            self.skipTest("Pillow clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        clipboard_image = sticky_notes.Image.new("RGB", (1, 1), (255, 0, 0))

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)

            with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=clipboard_image):
                for _ in range(3):
                    note.text.delete("1.0", "end")
                    note._hotkey_control_keypress(
                        self._control_key_event(keysym="v", keycode=86),
                    )
                    self.pump()

            attachments = list(self.app.attachments_dir.glob("pasted-image-*.png"))
            # All three pastes had identical bytes → one file, not three.
            self.assertEqual(len(attachments), 1, msg=f"expected 1 deduped file, got {attachments}")

    def test_attachment_path_for_content_reuses_existing_when_bytes_match(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            content = b"hello world"
            first_path, first_existed = sticky_notes.attachment_path_for_content(
                directory, filename="note.txt", content_bytes=content
            )
            self.assertFalse(first_existed)
            first_path.write_bytes(content)

            second_path, second_existed = sticky_notes.attachment_path_for_content(
                directory, filename="note.txt", content_bytes=content
            )
            self.assertEqual(second_path, first_path)
            self.assertTrue(second_existed)

            # Different bytes with the same filename must NOT overwrite.
            third_path, third_existed = sticky_notes.attachment_path_for_content(
                directory, filename="note.txt", content_bytes=b"different"
            )
            self.assertFalse(third_existed)
            self.assertNotEqual(third_path, first_path)

    def test_prune_orphan_attachments_moves_only_old_unreferenced_files_to_trash(self):
        note = self.note_a
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            self.app.attachments_dir.mkdir(parents=True, exist_ok=True)
            keep_path = self.app.attachments_dir / "keep.png"
            closed_path = self.app.attachments_dir / "closed.txt"
            orphan_path = self.app.attachments_dir / "orphan.png"
            recent_path = self.app.attachments_dir / "recent.png"
            for path in (keep_path, closed_path, orphan_path, recent_path):
                path.write_text(path.name, encoding="utf-8")
            old_time = time.time() - 7200
            for path in (keep_path, closed_path, orphan_path):
                os.utime(path, (old_time, old_time))

            note.text.delete("1.0", "end")
            note.text.insert("1.0", "![Keep](attachments/keep.png)")
            self.app.closed_notes = [
                {
                    "id": 99,
                    "x": 0,
                    "y": 0,
                    "width": 320,
                    "height": 260,
                    "body_height": 250,
                    "text": "[Closed](attachments/closed.txt)",
                    "theme_id": 0,
                    "layer_mode": "normal",
                    "collapsed": False,
                    "closed": True,
                }
            ]

            moved = self.app.prune_orphan_attachments(grace_seconds=3600)

            self.assertEqual([path.name for path in moved], ["orphan.png"])
            self.assertTrue(keep_path.exists())
            self.assertTrue(closed_path.exists())
            self.assertTrue(recent_path.exists())
            self.assertFalse(orphan_path.exists())
            self.assertTrue((self.app.attachments_dir / sticky_notes.ATTACHMENTS_TRASH_DIR_NAME / "orphan.png").exists())

    def test_control_v_escapes_markdown_destination_characters_for_single_clipboard_path(self):
        if sticky_notes.ImageGrab is None:
            self.skipTest("Pillow clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")

        with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=[r"C:\Temp\My File (1).png"]):
            result = note._hotkey_control_keypress(
                self._control_key_event(keysym="v", keycode=86),
            )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.get("1.0", "end-1c"), "![My File (1)](C:/Temp/My%20File%20%281%29.png)")
        self.assertEqual(note.text.get("sel.first", "sel.last"), "My File (1)")

    def test_control_v_escapes_markdown_destination_characters_for_multifile_clipboard_payload(self):
        if sticky_notes.ImageGrab is None:
            self.skipTest("Pillow clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")

        with patch.object(
            sticky_notes.ImageGrab,
            "grabclipboard",
            return_value=[r"C:\Temp\My File (1).png", r"C:\Temp\Read me (draft).txt"],
        ):
            result = note._hotkey_control_keypress(
                self._control_key_event(keysym="v", keycode=86),
            )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(
            note.text.get("1.0", "end-1c"),
            "![My File (1)](C:/Temp/My%20File%20%281%29.png)\n"
            "[Read me (draft).txt](C:/Temp/Read%20me%20%28draft%29.txt)",
        )

    def test_control_v_pasted_local_image_path_renders_in_preview_after_leaving_edit_mode(self):
        if sticky_notes.Image is None or sticky_notes.ImageTk is None or sticky_notes.ImageGrab is None:
            self.skipTest("Pillow preview clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+Xk7sAAAAASUVORK5CYII="

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            image_path = Path(tmp_dir) / "My File (1).png"
            image_path.write_bytes(base64.b64decode(image_b64))
            expected_path = sticky_notes.escape_markdown_destination("attachments/My File (1).png")

            with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=[str(image_path)]):
                result = note._hotkey_control_keypress(
                    self._control_key_event(keysym="v", keycode=86),
                )
            self.pump()

            self.assertEqual(result, "break")
            self.assertEqual(note.text.get("1.0", "end-1c"), f"![My File (1)]({expected_path})")
            self.assertEqual((self.app.attachments_dir / "My File (1).png").read_bytes(), image_path.read_bytes())

            self._setup_only_enter_nonediting_preview(note)
            self.pump(6)

            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertTrue(note.preview.image_names())

    def test_control_v_pasted_bitmap_renders_in_preview_after_leaving_edit_mode(self):
        if sticky_notes.Image is None or sticky_notes.ImageTk is None or sticky_notes.ImageGrab is None:
            self.skipTest("Pillow preview clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        clipboard_image = sticky_notes.Image.new("RGB", (1, 1), (255, 0, 0))

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)

            with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=clipboard_image):
                result = note._hotkey_control_keypress(
                    self._control_key_event(keysym="v", keycode=86),
                )
            self.pump()

            self.assertEqual(result, "break")
            self.assertRegex(
                note.text.get("1.0", "end-1c"),
                r"^!\[(pasted-image-[^\]]+)\]\(attachments/\1\.png\)$",
            )

            self._setup_only_enter_nonediting_preview(note)
            self.pump(6)

            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertTrue(note.preview.image_names())

    def test_control_v_pastes_file_url_image_as_renderable_local_preview(self):
        if sticky_notes.Image is None or sticky_notes.ImageTk is None:
            self.skipTest("Pillow preview support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+Xk7sAAAAASUVORK5CYII="

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            image_path = Path(tmp_dir) / "My File (2).png"
            image_path.write_bytes(base64.b64decode(image_b64))
            expected_path = sticky_notes.escape_markdown_destination("attachments/My File (2).png")

            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(image_path.as_uri())
            self.pump()

            result = note._hotkey_control_keypress(
                self._control_key_event(keysym="v", keycode=86),
            )
            self.pump()

            self.assertEqual(result, "break")
            self.assertEqual(note.text.get("1.0", "end-1c"), f"![My File (2)]({expected_path})")
            self.assertEqual((self.app.attachments_dir / "My File (2).png").read_bytes(), image_path.read_bytes())

            self._setup_only_enter_nonediting_preview(note)
            self.pump(6)

            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertTrue(note.preview.image_names())

    def test_control_v_multifile_clipboard_payload_renders_image_and_link_in_preview(self):
        if sticky_notes.Image is None or sticky_notes.ImageTk is None or sticky_notes.ImageGrab is None:
            self.skipTest("Pillow preview clipboard support unavailable")
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+Xk7sAAAAASUVORK5CYII="

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            image_path = Path(tmp_dir) / "My File (1).png"
            text_path = Path(tmp_dir) / "Read me (draft).txt"
            image_path.write_bytes(base64.b64decode(image_b64))
            text_path.write_text("hello", encoding="utf-8")

            with patch.object(sticky_notes.ImageGrab, "grabclipboard", return_value=[str(image_path), str(text_path)]):
                result = note._hotkey_control_keypress(
                    self._control_key_event(keysym="v", keycode=86),
                )
            self.pump()

            self.assertEqual(result, "break")
            inserted = note.text.get("1.0", "end-1c")
            self.assertIn("![My File (1)](attachments/My%20File%20%281%29.png)", inserted)
            self.assertIn("[Read me (draft).txt](attachments/Read%20me%20%28draft%29.txt)", inserted)
            self.assertEqual((self.app.attachments_dir / "My File (1).png").read_bytes(), image_path.read_bytes())
            self.assertEqual((self.app.attachments_dir / "Read me (draft).txt").read_text(encoding="utf-8"), "hello")

            self._setup_only_enter_nonediting_preview(note)
            self.pump(6)

            self.assertEqual(note.preview.winfo_manager(), "pack")
            self.assertTrue(note.preview.image_names())
            self.assertIn("Read me (draft).txt", note.preview.get("1.0", "end-1c"))

    def test_drag_file_insert_from_preview_copies_attachments_and_reenters_editor(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Files\n")
        note.text.mark_set("insert", "end-1c")
        note._hotkey_hide_controls(None)
        self.pump(6)
        self.assertEqual(note.preview.winfo_manager(), "pack")

        image_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+Xk7sAAAAASUVORK5CYII="
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            image_path = Path(tmp_dir) / "Dropped Image (1).png"
            text_path = Path(tmp_dir) / "Dropped File (draft).txt"
            image_path.write_bytes(base64.b64decode(image_b64))
            text_path.write_text("hello", encoding="utf-8")

            result = note._insert_dropped_files_as_markdown([str(image_path), str(text_path)])
            self.pump(6)

            self.assertTrue(result)
            self.assertTrue(note.controls_visible)
            self.assertEqual(note.text.winfo_manager(), "pack")
            self.assertFalse(note.preview.winfo_manager())
            self.assertIs(self.app.root.focus_get(), note.text)
            inserted = note.text.get("1.0", "end-1c")
            self.assertIn("![Dropped Image (1)](attachments/Dropped%20Image%20%281%29.png)", inserted)
            self.assertIn("[Dropped File (draft).txt](attachments/Dropped%20File%20%28draft%29.txt)", inserted)
            self.assertEqual((self.app.attachments_dir / "Dropped Image (1).png").read_bytes(), image_path.read_bytes())
            self.assertEqual((self.app.attachments_dir / "Dropped File (draft).txt").read_text(encoding="utf-8"), "hello")

            if sticky_notes.Image is not None and sticky_notes.ImageTk is not None:
                self._setup_only_enter_nonediting_preview(note)
                self.pump(6)
                self.assertEqual(note.preview.winfo_manager(), "pack")
                self.assertTrue(note.preview.image_names())
                self.assertIn("Dropped File (draft).txt", note.preview.get("1.0", "end-1c"))

    def test_drag_file_drop_point_on_preview_inserts_at_safe_source_boundary(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "# Files\n\n| A | B |\n|---|---|\n| one | two |")
        note.text.mark_set("insert", "1.0")
        note._hotkey_hide_controls(None)
        self.pump(6)
        self.assertEqual(note.preview.winfo_manager(), "pack")

        heading_index = note.preview.search("Files", "1.0", stopindex="end")
        bbox = note.preview.bbox(heading_index)
        self.assertIsNotNone(bbox)
        drop_point = (
            int(note.preview.winfo_rootx() - note.window.winfo_rootx() + bbox[0] + 2),
            int(note.preview.winfo_rooty() - note.window.winfo_rooty() + bbox[1] + 2),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            text_path = Path(tmp_dir) / "Dropped Safe.txt"
            text_path.write_text("hello", encoding="utf-8")

            result = note._insert_dropped_files_as_markdown([str(text_path)], drop_point=drop_point)

        self.assertTrue(result)
        source = note.text.get("1.0", "end-1c")
        self.assertTrue(source.startswith("# Files\n\n| A | B |"))
        self.assertTrue(source.endswith("[Dropped Safe.txt](attachments/Dropped%20Safe.txt)"))

    def test_text_drop_point_still_uses_editor_insert_location(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha\nomega")
        self.pump()
        bbox = note.text.bbox("2.0")
        self.assertIsNotNone(bbox)
        drop_point = (
            int(note.text.winfo_rootx() - note.window.winfo_rootx() + bbox[0]),
            int(note.text.winfo_rooty() - note.window.winfo_rooty() + bbox[1]),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            text_path = Path(tmp_dir) / "Dropped Editor.txt"
            text_path.write_text("hello", encoding="utf-8")

            result = note._insert_dropped_files_as_markdown([str(text_path)], drop_point=drop_point)

        self.assertTrue(result)
        self.assertIn(
            "alpha\n[Dropped Editor.txt](attachments/Dropped%20Editor.txt)omega",
            note.text.get("1.0", "end-1c"),
        )

    def test_drag_file_insert_from_collapsed_note_expands_and_copies_attachment(self):
        note = self.note_b
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "Collapsed body")
        note.toggle_collapsed()
        self.pump(6)
        self.assertTrue(note.is_collapsed)

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._use_temp_app_dir(tmp_dir)
            text_path = Path(tmp_dir) / "Dropped From Collapsed.txt"
            text_path.write_text("hello", encoding="utf-8")

            result = note._insert_dropped_files_as_markdown([str(text_path)])
            self.pump(6)

            self.assertTrue(result)
            self.assertFalse(note.is_collapsed)
            self.assertTrue(note.controls_visible)
            self.assertEqual(note.text.winfo_manager(), "pack")
            self.assertFalse(note.preview.winfo_manager())
            self.assertIs(self.app.root.focus_get(), note.text)
            self.assertIn(
                "[Dropped From Collapsed.txt](attachments/Dropped%20From%20Collapsed.txt)",
                note.text.get("1.0", "end-1c"),
            )
            self.assertEqual((self.app.attachments_dir / "Dropped From Collapsed.txt").read_text(encoding="utf-8"), "hello")

    def test_non_latin_control_a_selects_all_text(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "alpha beta")
        note.text.mark_set("insert", "end-1c")

        result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Cyrillic_ef", keycode=65),
        )
        self.pump()

        self.assertEqual(result, "break")
        self.assertEqual(note.text.index("sel.first"), "1.0")
        self.assertEqual(note.text.index("sel.last"), "1.10")

    def test_non_latin_control_c_and_x_copy_and_cut_selection(self):
        note = self.note_a
        self._set_active_note_via_focus_events(note)
        note.text.delete("1.0", "end")
        note.text.insert("1.0", "copy cut")
        note.text.tag_add("sel", "1.0", "1.4")
        note.text.mark_set("insert", "1.4")
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append("stale")
        self.pump()

        copy_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Cyrillic_es", keycode=67),
        )
        self.pump()
        self.assertEqual(copy_result, "break")
        self.assertEqual(self.app.root.clipboard_get(), "copy")

        note.text.tag_add("sel", "1.0", "1.4")
        cut_result = note._hotkey_control_keypress(
            self._control_key_event(keysym="Cyrillic_che", keycode=88),
        )
        self.pump()

        self.assertEqual(cut_result, "break")
        self.assertEqual(self.app.root.clipboard_get(), "copy")
        self.assertEqual(note.text.get("1.0", "end-1c"), " cut")

    def test_shifted_control_c_still_maps_to_next_color(self):
        self.assertEqual(
            sticky_notes.StickyNoteWindow._shortcut_action_for_keypress("Cyrillic_es", 67, 0x0001),
            "next_color",
        )

    def test_under_layer_ignores_single_transient_desktop_tick(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0

        with patch.object(note, "_apply_window_layer") as apply_layer:
            changed = note._sync_desktop_override(True, shell_covered=True)
            self.assertFalse(changed)
            self.assertFalse(note.desktop_override_active)
            self.assertEqual(note.desktop_override_streak, 1)

            changed = note._sync_desktop_override(False, shell_covered=False)
            self.assertFalse(changed)
            self.assertFalse(note.desktop_override_active)
            self.assertEqual(note.desktop_override_streak, 0)

        apply_layer.assert_not_called()

    def test_under_layer_requires_stable_desktop_before_promoting(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0

        with patch.object(note, "_apply_window_layer") as apply_layer:
            self.assertFalse(note._sync_desktop_override(True, shell_covered=True))
            self.assertFalse(note.desktop_override_active)
            self.assertEqual(note.desktop_override_streak, 1)

            changed = note._sync_desktop_override(True, shell_covered=True)
            self.assertTrue(changed)
            self.assertTrue(note.desktop_override_active)
            self.assertEqual(note.desktop_override_streak, sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED)

        apply_layer.assert_called_once_with(save=False, hwnd=None)

    def test_pinned_under_layer_never_promotes_desktop_override(self):
        note = self.note_a
        note.layer_mode = "under"
        note.pinned_desktops = True
        note.desktop_override_active = False
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED - 1

        with patch.object(note, "_apply_window_layer") as apply_layer:
            self.assertFalse(note._sync_desktop_override(True, shell_covered=True))
            self.assertFalse(note._sync_desktop_override(True, shell_covered=True))

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        apply_layer.assert_not_called()

    def test_pinned_under_layer_drops_existing_desktop_override(self):
        note = self.note_a
        note.layer_mode = "under"
        note.pinned_desktops = True
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED

        with patch.object(note, "_apply_window_layer") as apply_layer:
            changed = note._sync_desktop_override(True, shell_covered=True)

        self.assertTrue(changed)
        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        apply_layer.assert_called_once_with(save=False, hwnd=None)

    def test_under_layer_drops_desktop_override_immediately(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        self.app.root.focus_set()
        self.pump(6)
        self.assertFalse(self.app.focus_inside_any_note())

        with patch.object(note, "_apply_window_layer") as apply_layer:
            changed = note._sync_desktop_override(False, shell_covered=False)
            self.assertTrue(changed)
            self.assertFalse(note.desktop_override_active)
            self.assertEqual(note.desktop_override_streak, 0)

        apply_layer.assert_called_once_with(save=False, hwnd=None)

    def test_under_layer_ensure_visible_does_not_reapply_recent_desktop_override_each_tick(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        note.last_desktop_override_apply_at = 10.0

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes.time, "monotonic", return_value=10.5),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note.ensure_visible(desktop_mode=True)

        apply_layer.assert_not_called()

    def test_under_layer_passive_ensure_visible_does_not_restack_after_cooldown(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        note.last_desktop_override_apply_at = 10.0

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes.time, "monotonic", return_value=20.0),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note.ensure_visible(desktop_mode=True, allow_z_order_repair=False)

        self.assertTrue(note.desktop_override_active)
        apply_layer.assert_not_called()

    def test_under_layer_ensure_visible_reapplies_desktop_override_after_cooldown(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        note.last_desktop_override_apply_at = 10.0

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes.time, "monotonic", return_value=14.0),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note.ensure_visible(desktop_mode=True)

        apply_layer.assert_called_once_with(save=False, hwnd=unittest.mock.ANY)

    def test_minimize_guard_stable_desktop_recovers_covered_under_note(self):
        note = self.note_a
        original_notes = self.app.notes
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED - 1
        self.app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED - 1
        self.app.notes = {note.note_id: note}

        def record_layer_apply(*, save=True, hwnd=None):
            note.last_desktop_override_apply_at = 20.0

        try:
            with (
                patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
                patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
                patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
                patch.object(sticky_notes.user32, "IsIconic", return_value=0),
                patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
                patch.object(sticky_notes.time, "monotonic", return_value=20.0),
                patch.object(self.app.root, "after", return_value="after#guard"),
                patch.object(note, "_apply_window_layer", side_effect=record_layer_apply) as apply_layer,
            ):
                sticky_notes.StickyApp._minimize_guard_tick(self.app)
        finally:
            self.app.notes = original_notes

        self.assertTrue(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED)
        apply_layer.assert_called_once_with(save=False, hwnd=unittest.mock.ANY)

    def test_minimize_guard_does_not_promote_pinned_under_note_on_empty_desktop(self):
        note = self.note_a
        original_notes = self.app.notes
        note.layer_mode = "under"
        note.pinned_desktops = True
        note.desktop_override_active = False
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED - 1
        self.app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED - 1
        self.app.notes = {note.note_id: note}

        try:
            with (
                patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
                patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
                patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
                patch.object(sticky_notes.user32, "IsIconic", return_value=0),
                patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
                patch.object(self.app.root, "after", return_value="after#guard"),
                patch.object(note, "_apply_window_layer") as apply_layer,
            ):
                sticky_notes.StickyApp._minimize_guard_tick(self.app)
        finally:
            self.app.notes = original_notes

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        apply_layer.assert_not_called()

    def test_minimize_guard_stable_desktop_does_not_prime_uncovered_under_note(self):
        note = self.note_a
        original_notes = self.app.notes
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0
        self.app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED - 1
        self.app.notes = {note.note_id: note}

        try:
            with (
                patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
                patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
                patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
                patch.object(sticky_notes.user32, "IsIconic", return_value=0),
                patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
                patch.object(self.app.root, "after", return_value="after#guard"),
                patch.object(note, "_apply_window_layer") as apply_layer,
            ):
                sticky_notes.StickyApp._minimize_guard_tick(self.app)
        finally:
            self.app.notes = original_notes

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        apply_layer.assert_not_called()

    def test_over_layer_passive_ensure_visible_does_not_raise_when_visible_but_covered(self):
        note = self.note_a
        note.layer_mode = "over"
        note.shell_cover_streak = sticky_notes.SHELL_COVER_STREAK_REQUIRED

        with (
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(note, "_raise_above_desktop_shell") as raise_mock,
        ):
            note.ensure_visible(desktop_mode=True, allow_z_order_repair=False)

        self.assertEqual(note.shell_cover_streak, 0)
        raise_mock.assert_not_called()

    def test_ensure_visible_leaves_shell_cloaked_virtual_desktop_window_alone(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0
        note.shell_cover_streak = sticky_notes.SHELL_COVER_STREAK_REQUIRED

        with (
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=sticky_notes.DWM_CLOAKED_SHELL),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(sticky_notes, "desktop_shell_covers_window") as cover_mock,
            patch.object(sticky_notes, "set_dwm_bool_attribute") as set_dwm_mock,
            patch.object(sticky_notes.user32, "ShowWindow") as show_window_mock,
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note.ensure_visible(desktop_mode=False)

        self.assertEqual(note.shell_cover_streak, 0)
        cover_mock.assert_not_called()
        set_dwm_mock.assert_not_called()
        show_window_mock.assert_not_called()
        apply_layer.assert_not_called()

    def test_under_layer_focus_loss_to_desktop_preserves_visible_state_without_restack(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note._reapply_under_layer_after_focus_change()

        self.assertEqual(note.desktop_override_streak, 0)
        self.assertFalse(note.desktop_override_active)
        apply_layer.assert_not_called()

    def test_under_layer_focus_loss_to_desktop_preserves_existing_desktop_override_without_restack(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note._reapply_under_layer_after_focus_change()

        self.assertTrue(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED)
        apply_layer.assert_not_called()

    def test_under_layer_focus_loss_to_covered_desktop_records_intent_without_restack(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=True),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note._reapply_under_layer_after_focus_change()

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 1)
        apply_layer.assert_not_called()

    def test_refresh_under_layer_below_apps_clears_override_and_applies_bottom_layer(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        note.shell_cover_streak = sticky_notes.SHELL_COVER_STREAK_REQUIRED

        with (
            patch.object(note, "_cancel_tracked_window_callback") as cancel_callback,
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            refreshed = note.refresh_under_layer_below_apps()

        self.assertTrue(refreshed)
        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        self.assertEqual(note.shell_cover_streak, 0)
        cancel_callback.assert_called_once_with("desktop_override_lift")
        apply_layer.assert_called_once_with(save=False, hwnd=unittest.mock.ANY)

    def test_refresh_under_layer_below_apps_ignores_over_layer_note(self):
        note = self.note_a
        note.layer_mode = "over"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        note.shell_cover_streak = sticky_notes.SHELL_COVER_STREAK_REQUIRED

        with (
            patch.object(note, "_cancel_tracked_window_callback") as cancel_callback,
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            refreshed = note.refresh_under_layer_below_apps()

        self.assertFalse(refreshed)
        self.assertTrue(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED)
        self.assertEqual(note.shell_cover_streak, sticky_notes.SHELL_COVER_STREAK_REQUIRED)
        cancel_callback.assert_not_called()
        apply_layer.assert_not_called()

    def test_under_layer_desktop_override_survives_focus_transfer_to_sibling_note(self):
        self.note_a.layer_mode = "under"
        self.note_a.desktop_override_active = True
        self.note_a.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        self.note_b.layer_mode = "under"

        self._set_active_note_via_focus_events(self.note_a)
        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
            patch.object(self.note_a, "_apply_window_layer") as apply_layer,
        ):
            self._set_active_note_via_focus_events(self.note_b)

        self.assertTrue(self.note_a.desktop_override_active)
        self.assertEqual(self.note_a.desktop_override_streak, sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED)
        apply_layer.assert_not_called()

    def test_under_layer_ensure_visible_preserves_desktop_override_while_note_has_app_focus(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        self._set_active_note_via_focus_events(self.note_b)

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note.ensure_visible(desktop_mode=False)

        self.assertTrue(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED)
        apply_layer.assert_not_called()

    def test_under_layer_ensure_visible_drops_desktop_override_after_external_focus(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = True
        note.desktop_override_streak = sticky_notes.DESKTOP_OVERRIDE_STREAK_REQUIRED
        self._set_active_note_via_focus_events(self.note_b)
        self.app.root.focus_set()
        self.pump(6)

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
            patch.object(sticky_notes, "get_dwm_cloak_state", return_value=0),
            patch.object(sticky_notes.user32, "IsIconic", return_value=0),
            patch.object(sticky_notes.user32, "IsWindowVisible", return_value=1),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note.ensure_visible(desktop_mode=False)

        self.assertFalse(note.desktop_override_active)
        self.assertEqual(note.desktop_override_streak, 0)
        apply_layer.assert_called_once_with(save=False, hwnd=unittest.mock.ANY)

    def test_under_layer_focus_loss_to_non_desktop_reapplies_under_layer(self):
        note = self.note_a
        note.layer_mode = "under"
        note.desktop_override_active = False
        note.desktop_override_streak = 0

        with (
            patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False),
            patch.object(sticky_notes, "desktop_shell_covers_window", return_value=False),
            patch.object(note, "_apply_window_layer") as apply_layer,
        ):
            note._reapply_under_layer_after_focus_change()

        apply_layer.assert_called_once_with(save=False, hwnd=unittest.mock.ANY)


class StickyAppPersistenceTests(unittest.TestCase):
    @staticmethod
    def _note_set_payload(*, text: str, note_id: int = 1, next_id: int = 2) -> dict[str, object]:
        return {
            "next_id": next_id,
            "last_active_note_id": note_id,
            "notes": [
                {
                    "id": note_id,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": text,
                },
            ],
        }

    def _stub_app(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.next_id = 1
        app.notes = {}
        app.closed_notes = []
        app.last_active_note_id = None
        app._to_int = sticky_notes.StickyApp._to_int
        app._payload_snapshot = sticky_notes.StickyApp._payload_snapshot.__get__(app, sticky_notes.StickyApp)
        app._note_create_kwargs_from_payload_item = sticky_notes.StickyApp._note_create_kwargs_from_payload_item.__get__(
            app, sticky_notes.StickyApp
        )
        app._replace_notes_from_payload = sticky_notes.StickyApp._replace_notes_from_payload.__get__(
            app, sticky_notes.StickyApp
        )

        def fake_create_note(**kwargs):
            note = SimpleNamespace(note_id=kwargs["note_id"])
            app.notes[note.note_id] = note
            return note

        app.create_note = fake_create_note
        app._store_closed_note_snapshot = _no_op
        app._focus_note_after_batch_change = unittest.mock.Mock()
        app.save_now = unittest.mock.Mock()
        app.schedule_save = unittest.mock.Mock()
        return app

    def test_deserialize_note_payload_item_repairs_text_and_normalizes_geometry(self):
        payload = {
            "id": 7,
            "x": "10",
            "y": "20",
            "width": 180,
            "height": 90,
            "text": "Hello world",
            "tag_spans": {
                "fmt_b": [{"start": 0, "end": 5}],
            },
            "theme_id": "3",
            "layer_mode": "invalid",
        }

        note_state, changed = sticky_notes.deserialize_note_payload_item(payload)

        self.assertTrue(changed)
        self.assertEqual(note_state.text, "**Hello** world")
        self.assertEqual(note_state.width, sticky_notes.MIN_WIDTH)
        self.assertEqual(note_state.body_height, sticky_notes.MIN_BODY_HEIGHT)
        self.assertEqual(note_state.height, sticky_notes.MIN_BODY_HEIGHT + sticky_notes.HEADER_COLLAPSED_HEIGHT + sticky_notes.WINDOW_FRAME_PADDING)
        self.assertEqual(note_state.theme_id, 3)
        self.assertEqual(note_state.layer_mode, "over")
        self.assertEqual(payload["text"], "**Hello** world")
        self.assertNotIn("tag_spans", payload)

    def test_is_probable_markdown_image_source_requires_link_source_gate(self):
        # Bare text with image-suffix must NOT classify as a markdown image
        # source; otherwise pasting the literal word "photo.png" mangles it
        # into a broken `![photo](.../photo.png)` reference.
        self.assertFalse(sticky_notes.is_probable_markdown_image_source("photo.png"))
        self.assertFalse(sticky_notes.is_probable_markdown_image_source("see report.png"))
        self.assertFalse(sticky_notes.is_probable_markdown_image_source("mailto:a@b.png"))
        # Real image sources (URL / drive path / data URI) still classify.
        self.assertTrue(sticky_notes.is_probable_markdown_image_source("http://x/a.png"))
        self.assertTrue(sticky_notes.is_probable_markdown_image_source(r"C:\Users\me\img.png"))
        self.assertTrue(sticky_notes.is_probable_markdown_image_source("data:image/png;base64,aGVsbG8="))

    def test_resolve_markdown_asset_source_unquotes_escaped_local_paths(self):
        resolved = sticky_notes.resolve_markdown_asset_source(
            REPO_ROOT,
            "C:/Temp/My%20File%20%281%29.png",
        )

        self.assertIsInstance(resolved, Path)
        self.assertEqual(resolved.as_posix(), "C:/Temp/My File (1).png")

    def test_preview_image_loader_blocks_remote_data_unc_and_outside_paths(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            app_dir = Path(tmp_dir) / "app"
            app_dir.mkdir()
            outside = Path(tmp_dir) / "outside.png"
            outside.write_bytes(b"not really an image")
            cache: dict[str, bytes | None] = {}

            self.assertIsNone(sticky_notes.load_markdown_image_bytes(app_dir, "https://example.invalid/a.png", cache))
            self.assertIsNone(sticky_notes.load_markdown_image_bytes(app_dir, "data:image/png;base64,aGVsbG8=", cache))
            self.assertIsNone(sticky_notes.load_markdown_image_bytes(app_dir, r"\\server\share\a.png", cache))
            self.assertIsNone(sticky_notes.load_markdown_image_bytes(app_dir, str(outside), cache))

    def test_preview_image_loader_allows_small_app_local_attachment(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            app_dir = Path(tmp_dir) / "app"
            image_path = app_dir / "attachments" / "tiny.png"
            image_path.parent.mkdir(parents=True)
            image_path.write_bytes(b"tiny-bytes")

            loaded = sticky_notes.load_markdown_image_bytes(app_dir, "attachments/tiny.png", {})

        self.assertEqual(loaded, b"tiny-bytes")

    def test_preview_image_loader_blocks_oversized_app_local_attachment(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            app_dir = Path(tmp_dir) / "app"
            image_path = app_dir / "attachments" / "huge.png"
            image_path.parent.mkdir(parents=True)
            image_path.write_bytes(b"x" * (sticky_notes.MAX_MARKDOWN_PREVIEW_IMAGE_BYTES + 1))

            loaded = sticky_notes.load_markdown_image_bytes(app_dir, "attachments/huge.png", {})

        self.assertIsNone(loaded)

    def test_export_note_to_markdown_path_writes_raw_text(self):
        app = self._stub_app()
        note = SimpleNamespace(
            note_id=7,
            snapshot=lambda: {
                "id": 7,
                "text": "# Heading\n\nBody",
            },
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            export_path = Path(tmp_dir) / "note.md"
            sticky_notes.StickyApp.export_note_to_path(app, note, export_path)

            self.assertEqual(export_path.read_text(encoding="utf-8"), "# Heading\n\nBody")

    def test_export_all_notes_to_json_path_writes_open_and_closed_payload(self):
        app = self._stub_app()
        app.next_id = 4
        app.last_active_note_id = 2
        app.notes = {
            2: SimpleNamespace(
                snapshot=lambda: {
                    "id": 2,
                    "text": "Open note",
                }
            )
        }
        app.closed_notes = [{"id": 3, "text": "Closed note", "closed": True}]

        with tempfile.TemporaryDirectory() as tmp_dir:
            export_path = Path(tmp_dir) / "notes.json"
            sticky_notes.StickyApp.export_all_notes_to_path(app, export_path)

            payload = sticky_notes.json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["next_id"], 4)
        self.assertEqual(payload["last_active_note_id"], 2)
        self.assertEqual(len(payload["notes"]), 2)
        self.assertEqual(payload["notes"][1]["closed"], True)

    def test_load_payload_from_disk_prefers_backup_when_primary_is_default_empty_note(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text="")
        backup_payload = self._note_set_payload(text="Recovered note", note_id=7, next_id=8)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertTrue(loaded_from_backup)
        self.assertEqual(payload["last_active_note_id"], 7)
        self.assertEqual(payload["notes"][0]["text"], "Recovered note")

    def test_load_payload_from_disk_prefers_backup_when_primary_is_marker_only_note(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text=" - ")
        backup_payload = self._note_set_payload(text="Recovered note", note_id=7, next_id=8)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertTrue(loaded_from_backup)
        self.assertEqual(payload["last_active_note_id"], 7)
        self.assertEqual(payload["notes"][0]["text"], "Recovered note")

    def test_load_payload_from_disk_prefers_backup_when_primary_is_task_marker_only_note(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text="- [x]")
        backup_payload = self._note_set_payload(text="Recovered note", note_id=7, next_id=8)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertTrue(loaded_from_backup)
        self.assertEqual(payload["notes"][0]["text"], "Recovered note")

    def test_load_payload_from_disk_prefers_backup_when_primary_has_multiple_empty_notes(self):
        app = self._stub_app()
        primary_payload = {
            "next_id": 3,
            "last_active_note_id": 2,
            "notes": [
                {"id": 1, "text": ""},
                {"id": 2, "text": "   "},
            ],
        }
        backup_payload = self._note_set_payload(text="Recovered note", note_id=7, next_id=8)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertTrue(loaded_from_backup)
        self.assertEqual(payload["notes"][0]["text"], "Recovered note")

    def test_payload_recovery_score_treats_marker_only_note_as_low_confidence(self):
        marker_payload = self._note_set_payload(text=" - ")
        task_marker_payload = self._note_set_payload(text="- [x]")
        multi_empty_payload = {
            "next_id": 3,
            "last_active_note_id": 2,
            "notes": [
                {"id": 1, "text": ""},
                {"id": 2, "text": "   "},
            ],
        }
        meaningful_symbol_payload = self._note_set_payload(text="\u2705")

        self.assertFalse(sticky_notes.note_payload_recovery_score(marker_payload).is_recoverable())
        self.assertFalse(sticky_notes.note_payload_recovery_score(task_marker_payload).is_recoverable())
        self.assertFalse(sticky_notes.note_payload_recovery_score(multi_empty_payload).is_recoverable())
        self.assertTrue(sticky_notes.note_payload_recovery_score(meaningful_symbol_payload).is_recoverable())

    def test_load_payload_from_disk_uses_daily_backup_when_primary_and_backup_are_low_confidence(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text="- [x]")
        backup_payload = self._note_set_payload(text="")
        daily_payload = self._note_set_payload(text="Recovered daily note", note_id=7, next_id=8)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.daily_backup_dir = Path(tmp_dir) / sticky_notes.DAILY_BACKUP_DIR_NAME
            app.daily_backup_dir.mkdir()
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")
            (app.daily_backup_dir / "notes-2026-05-09.json").write_text(
                sticky_notes.json.dumps(daily_payload),
                encoding="utf-8",
            )

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertTrue(loaded_from_backup)
        self.assertEqual(payload["last_active_note_id"], 7)
        self.assertEqual(payload["notes"][0]["text"], "Recovered daily note")

    def test_load_payload_from_disk_prefers_stronger_daily_backup_over_weaker_rolling_backup(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text="- [x]")
        backup_payload = self._note_set_payload(text="Older rolling note", note_id=5, next_id=6)
        daily_payload = {
            "next_id": 9,
            "last_active_note_id": 8,
            "notes": [
                {"id": 7, "text": "Recovered daily note"},
                {"id": 8, "text": "Recovered daily extra"},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.daily_backup_dir = Path(tmp_dir) / sticky_notes.DAILY_BACKUP_DIR_NAME
            app.daily_backup_dir.mkdir()
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")
            (app.daily_backup_dir / "notes-2026-05-09.json").write_text(
                sticky_notes.json.dumps(daily_payload),
                encoding="utf-8",
            )

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertTrue(loaded_from_backup)
        self.assertEqual(payload["last_active_note_id"], 8)
        self.assertEqual(len(payload["notes"]), 2)

    def test_load_payload_from_disk_keeps_low_confidence_primary_when_no_recovery_source_exists(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text="- [x]")

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertFalse(loaded_from_backup)
        self.assertEqual(payload["notes"][0]["text"], "- [x]")

    def test_load_payload_from_disk_keeps_recoverable_primary_over_backup(self):
        app = self._stub_app()
        primary_payload = self._note_set_payload(text="Current note", note_id=3, next_id=4)
        backup_payload = {
            "next_id": 9,
            "last_active_note_id": 8,
            "notes": [
                {"id": 8, "text": "Older note"},
                {"id": 9, "text": "Older extra note"},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(primary_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            payload, loaded_from_backup = sticky_notes.StickyApp._load_payload_from_disk(app)

        self.assertFalse(loaded_from_backup)
        self.assertEqual(payload["last_active_note_id"], 3)
        self.assertEqual(payload["notes"][0]["text"], "Current note")

    def test_save_now_preserves_existing_recoverable_payload_before_writing_empty_note(self):
        app = self._stub_app()
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_after_id = None
        app.save_now = sticky_notes.StickyApp.save_now.__get__(app, sticky_notes.StickyApp)
        empty_payload = self._note_set_payload(text="")
        existing_payload = self._note_set_payload(text="Existing note", note_id=5, next_id=6)
        app._payload_snapshot = unittest.mock.Mock(return_value=empty_payload)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(existing_payload), encoding="utf-8")

            app.save_now()

            saved_payload = sticky_notes.json.loads(app.data_path.read_text(encoding="utf-8"))
            backup_payload = sticky_notes.json.loads(app.backup_path.read_text(encoding="utf-8"))

        self.assertEqual(saved_payload["notes"][0]["text"], "")
        self.assertEqual(backup_payload["notes"][0]["text"], "Existing note")

    def test_save_now_does_not_replace_recoverable_backup_from_empty_primary(self):
        app = self._stub_app()
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_after_id = None
        app.save_now = sticky_notes.StickyApp.save_now.__get__(app, sticky_notes.StickyApp)
        empty_payload = self._note_set_payload(text="")
        backup_payload = self._note_set_payload(text="Recovered note", note_id=7, next_id=8)
        app._payload_snapshot = unittest.mock.Mock(return_value=empty_payload)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(empty_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            app.save_now()

            saved_backup = sticky_notes.json.loads(app.backup_path.read_text(encoding="utf-8"))

        self.assertEqual(saved_backup["notes"][0]["text"], "Recovered note")

    def test_save_now_does_not_replace_recoverable_backup_from_marker_only_primary(self):
        app = self._stub_app()
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_after_id = None
        app.save_now = sticky_notes.StickyApp.save_now.__get__(app, sticky_notes.StickyApp)
        marker_payload = self._note_set_payload(text=" - ")
        backup_payload = self._note_set_payload(text="Recovered note", note_id=7, next_id=8)
        app._payload_snapshot = unittest.mock.Mock(return_value=marker_payload)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.data_path.write_text(sticky_notes.json.dumps(marker_payload), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")

            app.save_now()

            saved_backup = sticky_notes.json.loads(app.backup_path.read_text(encoding="utf-8"))

        self.assertEqual(saved_backup["notes"][0]["text"], "Recovered note")

    def test_save_now_prunes_attachments_against_recoverable_backup_when_current_payload_is_marker_only(self):
        app = self._stub_app()
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_after_id = None
        app.save_now = sticky_notes.StickyApp.save_now.__get__(app, sticky_notes.StickyApp)
        app._payload_snapshot = unittest.mock.Mock(return_value=self._note_set_payload(text=" - "))
        backup_payload = self._note_set_payload(text="![Keep](attachments/keep.png)", note_id=7, next_id=8)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.attachments_dir = Path(tmp_dir) / "attachments"
            app.attachments_dir.mkdir()
            app.data_path.write_text(sticky_notes.json.dumps(self._note_set_payload(text=" - ")), encoding="utf-8")
            app.backup_path.write_text(sticky_notes.json.dumps(backup_payload), encoding="utf-8")
            keep_path = app.attachments_dir / "keep.png"
            orphan_path = app.attachments_dir / "orphan.png"
            keep_path.write_text("keep", encoding="utf-8")
            orphan_path.write_text("orphan", encoding="utf-8")
            old_time = time.time() - (2 * sticky_notes.ATTACHMENT_ORPHAN_GRACE_SECONDS)
            os.utime(keep_path, (old_time, old_time))
            os.utime(orphan_path, (old_time, old_time))

            app.save_now()

            trash_path = app.attachments_dir / sticky_notes.ATTACHMENTS_TRASH_DIR_NAME / "orphan.png"
            saved_backup = sticky_notes.json.loads(app.backup_path.read_text(encoding="utf-8"))

            self.assertTrue(keep_path.exists())
            self.assertFalse(orphan_path.exists())
            self.assertTrue(trash_path.exists())
            self.assertEqual(saved_backup["notes"][0]["text"], "![Keep](attachments/keep.png)")

    def test_save_now_writes_daily_backup_for_recoverable_payload(self):
        app = self._stub_app()
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_after_id = None
        app.save_now = sticky_notes.StickyApp.save_now.__get__(app, sticky_notes.StickyApp)
        payload = self._note_set_payload(text="Daily backup note", note_id=5, next_id=6)
        app._payload_snapshot = unittest.mock.Mock(return_value=payload)

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.daily_backup_dir = Path(tmp_dir) / sticky_notes.DAILY_BACKUP_DIR_NAME

            app.save_now()

            daily_path = app._daily_backup_path_for_date()
            daily_payload = sticky_notes.json.loads(daily_path.read_text(encoding="utf-8"))

        self.assertEqual(daily_payload["notes"][0]["text"], "Daily backup note")

    def test_daily_backup_does_not_replace_better_existing_payload(self):
        app = self._stub_app()
        existing_payload = self._note_set_payload(text="Existing daily note", note_id=5, next_id=6)
        marker_payload = self._note_set_payload(text=" - ")

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.daily_backup_dir = Path(tmp_dir) / sticky_notes.DAILY_BACKUP_DIR_NAME
            daily_path = app._daily_backup_path_for_date("2026-05-09")
            daily_path.parent.mkdir(parents=True)
            daily_path.write_text(sticky_notes.json.dumps(existing_payload, indent=2), encoding="utf-8")

            result = app._write_daily_backup_if_needed(
                marker_payload,
                sticky_notes.json.dumps(marker_payload, indent=2),
                date_key="2026-05-09",
            )
            saved_payload = sticky_notes.json.loads(daily_path.read_text(encoding="utf-8"))

        self.assertIsNone(result)
        self.assertEqual(saved_payload["notes"][0]["text"], "Existing daily note")

    def test_daily_backup_replaces_lower_score_same_day_payload(self):
        app = self._stub_app()
        existing_payload = self._note_set_payload(text="Earlier note", note_id=5, next_id=6)
        better_payload = {
            "next_id": 8,
            "last_active_note_id": 7,
            "notes": [
                {"id": 5, "text": "Earlier note"},
                {"id": 7, "text": "Later note"},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.daily_backup_dir = Path(tmp_dir) / sticky_notes.DAILY_BACKUP_DIR_NAME
            daily_path = app._daily_backup_path_for_date("2026-05-09")
            daily_path.parent.mkdir(parents=True)
            daily_path.write_text(sticky_notes.json.dumps(existing_payload, indent=2), encoding="utf-8")

            result = app._write_daily_backup_if_needed(
                better_payload,
                sticky_notes.json.dumps(better_payload, indent=2),
                date_key="2026-05-09",
            )
            saved_payload = sticky_notes.json.loads(daily_path.read_text(encoding="utf-8"))

        self.assertEqual(result, daily_path)
        self.assertEqual(len(saved_payload["notes"]), 2)
        self.assertEqual(saved_payload["notes"][1]["text"], "Later note")

    def test_import_from_markdown_path_creates_new_note_with_file_text(self):
        app = self._stub_app()
        app._get_last_active_note = lambda: None
        app.create_note = unittest.mock.Mock(return_value=SimpleNamespace(note_id=5))

        with tempfile.TemporaryDirectory() as tmp_dir:
            import_path = Path(tmp_dir) / "note.md"
            import_path.write_text("Imported body", encoding="utf-8")

            count = sticky_notes.StickyApp.import_from_path(app, import_path)

        self.assertEqual(count, 1)
        app.create_note.assert_called_once_with(inherit_from=None, text_value="Imported body")
        app.save_now.assert_called_once_with()

    def test_import_from_json_path_creates_visible_notes_preserves_archive_and_saves_once(self):
        app = self._stub_app()
        created_notes = []

        def fake_create_note(**kwargs):
            note = SimpleNamespace(note_id=len(created_notes) + 10)
            created_notes.append((kwargs, note))
            return note

        app.create_note = fake_create_note
        app._focus_note_after_batch_change = unittest.mock.Mock()

        payload = {
            "notes": [
                {
                    "id": 1,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": "Imported note",
                },
                {
                    "id": 2,
                    "text": "Archived",
                    "closed": True,
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            import_path = Path(tmp_dir) / "notes.json"
            import_path.write_text(sticky_notes.json.dumps(payload), encoding="utf-8")

            count = sticky_notes.StickyApp.import_from_path(app, import_path)

        self.assertEqual(count, 1)
        self.assertEqual(len(created_notes), 1)
        self.assertEqual(len(app.closed_notes), 1)
        self.assertEqual(app.closed_notes[0]["id"], 2)
        self.assertEqual(app.closed_notes[0]["text"], "Archived")
        self.assertTrue(app.closed_notes[0]["closed"])
        self.assertIsNone(created_notes[0][0]["note_id"])
        self.assertTrue(created_notes[0][0]["from_load"])
        app.schedule_save.assert_not_called()
        app.save_now.assert_called_once_with()
        app._focus_note_after_batch_change.assert_called_once_with(created_notes[0][1])

    def test_import_from_json_path_with_only_closed_notes_preserves_archive_and_saves(self):
        app = self._stub_app()
        app.closed_notes = [{"id": 3, "text": "Old archive", "closed": True}]

        payload = {
            "notes": [
                {"id": 3, "text": "Imported archive", "closed": True},
                {"id": 4, "text": "Second imported archive", "closed": True},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            import_path = Path(tmp_dir) / "notes.json"
            import_path.write_text(sticky_notes.json.dumps(payload), encoding="utf-8")

            count = sticky_notes.StickyApp.import_from_path(app, import_path)

        self.assertEqual(count, 0)
        self.assertEqual([(item["id"], item["text"], item["closed"]) for item in app.closed_notes], [
            (3, "Imported archive", True),
            (4, "Second imported archive", True),
        ])
        app.save_now.assert_called_once_with()

    def test_reopen_last_closed_note_reuses_shared_note_state_parser(self):
        app = self._stub_app()
        app.closed_notes = [
            {
                "id": 7,
                "x": 10,
                "y": 20,
                "width": 180,
                "height": 90,
                "text": "Archived note",
                "layer_mode": "invalid",
            }
        ]
        app.create_note = unittest.mock.Mock(return_value=SimpleNamespace(note_id=7))

        note = sticky_notes.StickyApp.reopen_last_closed_note(app)

        self.assertEqual(note.note_id, 7)
        kwargs = app.create_note.call_args.kwargs
        self.assertEqual(kwargs["note_id"], 7)
        self.assertEqual(kwargs["width"], sticky_notes.MIN_WIDTH)
        self.assertEqual(kwargs["body_height"], sticky_notes.MIN_BODY_HEIGHT)
        self.assertEqual(kwargs["layer_mode"], "over")
        self.assertFalse(kwargs["from_load"])
        app.schedule_save.assert_called_once_with()

    def test_closed_note_bin_entries_are_newest_first_bounded_and_human_readable(self):
        entries = sticky_notes.closed_note_bin_entries([
            {"id": 1, "text": "# Older title"},
            {"id": 2, "text": "\n\t"},
            {"text": "Missing id"},
            {"id": 3, "text": "x" * (sticky_notes.BIN_NOTE_LABEL_MAX_CHARS + 20)},
        ])

        self.assertEqual([entry.note_id for entry in entries], [3, 2, 1])
        self.assertEqual(entries[1].label, sticky_notes.BIN_EMPTY_NOTE_LABEL)
        self.assertEqual(entries[2].label, "Older title")
        self.assertEqual(len(entries[0].label), sticky_notes.BIN_NOTE_LABEL_MAX_CHARS)
        self.assertTrue(entries[0].label.endswith("..."))

    def test_closed_note_read_paths_do_not_migrate_or_mutate_archive_records(self):
        archived = {
            "id": 4,
            "text": "<strong>Legacy</strong>",
            "closed": True,
        }
        original = json.loads(json.dumps(archived))

        entries = sticky_notes.closed_note_bin_entries([archived])
        archive_match = sticky_notes.closed_note_archive_match([archived], 4)

        self.assertEqual(entries[0].label, "Legacy")
        self.assertIsNotNone(archive_match)
        self.assertEqual(archive_match[1].text, "**Legacy**")
        self.assertEqual(archived, original)

    def test_reopen_closed_note_restores_selected_id_and_leaves_other_archives(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        selected = {"id": 4, "text": "Selected"}
        other = {"id": 5, "text": "Other"}
        app.closed_notes = [selected, other]
        app.notes = {}
        app.closed_notes_bin_window = None
        app.create_note = unittest.mock.Mock(return_value=SimpleNamespace(note_id=4))
        app.schedule_save = unittest.mock.Mock()

        restored = sticky_notes.StickyApp.reopen_closed_note(app, 4)

        self.assertEqual(restored.note_id, 4)
        self.assertEqual(app.closed_notes, [other])
        self.assertEqual(app.create_note.call_args.kwargs["note_id"], 4)
        app.schedule_save.assert_called_once_with()

    def test_reopen_closed_note_create_failure_keeps_archive_recoverable(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        selected = {"id": 4, "text": "Selected"}
        app.closed_notes = [selected]
        app.notes = {}
        app.closed_notes_bin_window = None
        app.create_note = unittest.mock.Mock(side_effect=RuntimeError("create failed"))
        app.schedule_save = unittest.mock.Mock()

        with self.assertRaisesRegex(RuntimeError, "create failed"):
            sticky_notes.StickyApp.reopen_closed_note(app, 4)

        self.assertEqual(app.closed_notes, [selected])
        app.schedule_save.assert_not_called()

    def test_import_from_json_path_rolls_back_partial_notes_on_failure(self):
        app = self._stub_app()
        created_notes = []

        def fake_create_note(**kwargs):
            note = SimpleNamespace(note_id=len(created_notes) + 10, destroy=unittest.mock.Mock())
            created_notes.append(note)
            app.notes[note.note_id] = note
            if len(created_notes) == 2:
                raise RuntimeError("boom")
            return note

        app.create_note = fake_create_note

        payload = {
            "notes": [
                {"text": "one"},
                {"text": "two"},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            import_path = Path(tmp_dir) / "notes.json"
            import_path.write_text(sticky_notes.json.dumps(payload), encoding="utf-8")

            with self.assertRaises(RuntimeError):
                sticky_notes.StickyApp.import_from_path(app, import_path)

        self.assertEqual(app.notes, {})
        self.assertEqual(created_notes[0].destroy.call_count, 1)
        self.assertEqual(created_notes[1].destroy.call_count, 1)
        self.assertEqual(app.next_id, 1)
        self.assertIsNone(app.last_active_note_id)

    def test_import_from_json_path_restores_closed_archive_on_failure(self):
        app = self._stub_app()
        app.next_id = 41
        app.last_active_note_id = 5
        app.closed_notes = [{"id": 41, "text": "archived", "closed": True}]

        def fake_create_note(**kwargs):
            note = SimpleNamespace(note_id=41, destroy=unittest.mock.Mock())
            app.notes[41] = note
            app.closed_notes = []
            raise RuntimeError("boom")

        app.create_note = fake_create_note

        payload = {
            "notes": [
                {"text": "one"},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            import_path = Path(tmp_dir) / "notes.json"
            import_path.write_text(sticky_notes.json.dumps(payload), encoding="utf-8")

            with self.assertRaises(RuntimeError):
                sticky_notes.StickyApp.import_from_path(app, import_path)

        self.assertEqual(app.closed_notes, [{"id": 41, "text": "archived", "closed": True}])
        self.assertEqual(app.next_id, 41)
        self.assertEqual(app.last_active_note_id, 5)

    def test_restore_from_path_replaces_live_notes_and_persists_immediately(self):
        app = self._stub_app()
        old_note = SimpleNamespace(
            destroy=unittest.mock.Mock(),
            snapshot=lambda: {
                "id": 99,
                "x": 30,
                "y": 40,
                "width": 220,
                "height": 180,
                "body_height": 150,
                "text": "Old note",
                "theme_id": 0,
                "layer_mode": "over",
                "collapsed": False,
            },
        )
        app.notes = {99: old_note}
        app.closed_notes = [{"id": 5, "closed": True}]
        app._focus_note_after_batch_change = unittest.mock.Mock()
        app._store_closed_note_snapshot = unittest.mock.Mock()

        def fake_create_note(**kwargs):
            note_id = kwargs.get("note_id") if kwargs.get("note_id") is not None else 1
            note = SimpleNamespace(note_id=note_id)
            app.notes[note_id] = note
            return note

        app.create_note = fake_create_note

        payload = {
            "next_id": 8,
            "last_active_note_id": 7,
            "notes": [
                {
                    "id": 7,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": "Recovered note",
                },
                {
                    "id": 6,
                    "text": "Archived note",
                    "closed": True,
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            restore_path = Path(tmp_dir) / "backup.json"
            restore_path.write_text(sticky_notes.json.dumps(payload), encoding="utf-8")

            count = sticky_notes.StickyApp.restore_from_path(app, restore_path)

        self.assertEqual(count, 1)
        old_note.destroy.assert_called_once_with()
        app.save_now.assert_called_once_with()
        app._store_closed_note_snapshot.assert_called_once()
        self.assertEqual(app.last_active_note_id, 7)
        app._focus_note_after_batch_change.assert_called_once_with(app.notes[7])

    def test_restore_from_path_rolls_back_to_previous_notes_when_rebuild_fails(self):
        app = self._stub_app()
        old_note = SimpleNamespace(
            note_id=99,
            destroy=unittest.mock.Mock(),
            snapshot=lambda: {
                "id": 99,
                "x": 40,
                "y": 50,
                "width": 220,
                "height": 180,
                "body_height": 150,
                "text": "Original note",
                "theme_id": 0,
                "layer_mode": "over",
                "collapsed": False,
            },
        )
        app.notes = {99: old_note}
        app.last_active_note_id = 99

        recreated: list[int | None] = []

        def fake_create_note(**kwargs):
            note_id = kwargs.get("note_id")
            if note_id == 7:
                raise RuntimeError("restore boom")
            note = SimpleNamespace(note_id=note_id, destroy=unittest.mock.Mock())
            app.notes[note.note_id] = note
            recreated.append(note_id)
            return note

        app.create_note = fake_create_note

        payload = {
            "next_id": 8,
            "last_active_note_id": 7,
            "notes": [
                {
                    "id": 7,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": "Recovered note",
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            restore_path = Path(tmp_dir) / "backup.json"
            restore_path.write_text(sticky_notes.json.dumps(payload), encoding="utf-8")

            with self.assertRaises(RuntimeError):
                sticky_notes.StickyApp.restore_from_path(app, restore_path)

        self.assertEqual(sorted(app.notes.keys()), [99])
        self.assertEqual(recreated, [99])
        old_note.destroy.assert_called_once_with()
        app.save_now.assert_not_called()

    def test_restore_from_path_rolls_back_disk_after_post_primary_save_failure(self):
        app = self._stub_app()
        previous_payload = self._note_set_payload(text="Original note", note_id=99, next_id=100)
        restored_payload = self._note_set_payload(text="Restored note", note_id=7, next_id=8)
        old_note = SimpleNamespace(
            note_id=99,
            destroy=unittest.mock.Mock(),
            snapshot=lambda: previous_payload["notes"][0],
        )
        app.notes = {99: old_note}
        app.last_active_note_id = 99
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_after_id = None
        app.save_now = sticky_notes.StickyApp.save_now.__get__(app, sticky_notes.StickyApp)
        app._preserve_current_data_as_backup = sticky_notes.StickyApp._preserve_current_data_as_backup.__get__(app, sticky_notes.StickyApp)
        app._attachment_prune_payload_for_save = sticky_notes.StickyApp._attachment_prune_payload_for_save.__get__(app, sticky_notes.StickyApp)
        app.prune_orphan_attachments = unittest.mock.Mock()
        app._write_daily_backup_if_needed = unittest.mock.Mock(side_effect=OSError("daily backup failed"))
        app._focus_note_after_batch_change = unittest.mock.Mock()

        def fake_create_note(**kwargs):
            note_id = kwargs.get("note_id")
            text_value = kwargs.get("text_value", "")
            note = SimpleNamespace(
                note_id=note_id,
                destroy=unittest.mock.Mock(),
                snapshot=lambda note_id=note_id, text_value=text_value: {"id": note_id, "text": text_value},
            )
            app.notes[note.note_id] = note
            return note

        app.create_note = fake_create_note

        with tempfile.TemporaryDirectory() as tmp_dir:
            app.data_path = Path(tmp_dir) / "notes.json"
            app.backup_path = Path(tmp_dir) / "notes.json.bak"
            app.daily_backup_dir = Path(tmp_dir) / sticky_notes.DAILY_BACKUP_DIR_NAME
            app.attachments_dir = Path(tmp_dir) / sticky_notes.ATTACHMENTS_DIR_NAME
            app.data_path.write_text(sticky_notes.json.dumps(previous_payload, indent=2), encoding="utf-8")
            restore_path = Path(tmp_dir) / "restore.json"
            restore_path.write_text(sticky_notes.json.dumps(restored_payload, indent=2), encoding="utf-8")

            with self.assertRaises(OSError):
                sticky_notes.StickyApp.restore_from_path(app, restore_path)

            disk_payload = sticky_notes.json.loads(app.data_path.read_text(encoding="utf-8"))

        self.assertEqual(disk_payload["notes"][0]["text"], "Original note")
        self.assertEqual(sorted(app.notes.keys()), [99])
        self.assertEqual(app.last_active_note_id, 99)

    def test_periodic_autosave_reschedules_after_save_failure(self):
        app = self._stub_app()
        app.periodic_save_after_id = "old"
        app.save_now = unittest.mock.Mock(side_effect=OSError("disk full"))
        app.root = SimpleNamespace(after=unittest.mock.Mock(return_value="next"))

        with self.assertRaises(OSError):
            sticky_notes.StickyApp._periodic_autosave(app)

        self.assertEqual(app.periodic_save_after_id, "next")
        app.root.after.assert_called_once_with(sticky_notes.AUTOSAVE_INTERVAL_MS, app._periodic_autosave)

    def test_flush_pending_save_cancels_pending_debounce_and_saves(self):
        app = self._stub_app()
        app.save_after_id = "after-1"
        app.root = SimpleNamespace(after_cancel=unittest.mock.Mock())
        app.save_now = unittest.mock.Mock()

        self.assertTrue(sticky_notes.StickyApp.flush_pending_save(app, reason="test"))

        app.root.after_cancel.assert_called_once_with("after-1")
        app.save_now.assert_called_once_with()
        self.assertIsNone(app.save_after_id)

    def test_run_teardown_flushes_pending_save_before_closing_instance(self):
        app = self._stub_app()
        app.root = SimpleNamespace(mainloop=unittest.mock.Mock())
        app.flush_pending_save = unittest.mock.Mock(return_value=True)
        app.exit_save_committed = False
        app.runtime_command_after_id = None
        app.tray_icon = None
        coordinator = SimpleNamespace(close=unittest.mock.Mock())
        app.instance_coordinator = coordinator

        sticky_notes.StickyApp.run(app)

        app.flush_pending_save.assert_called_once_with(reason="run-finally")
        coordinator.close.assert_called_once_with()
        self.assertIsNone(app.instance_coordinator)

    def test_load_notes_persists_migrated_legacy_payload_immediately(self):
        app = self._stub_app()
        payload = {
            "next_id": 12,
            "last_active_note_id": 11,
            "notes": [
                {
                    "id": 11,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": "Hello world",
                    "tag_spans": {
                        "fmt_b": [{"start": 0, "end": 5}],
                    },
                },
            ],
        }

        with patch.object(app, "_load_payload_from_disk", return_value=(payload, False)):
            sticky_notes.StickyApp._load_notes(app)

        app.save_now.assert_called_once_with()
        app.schedule_save.assert_not_called()
        self.assertEqual(payload["notes"][0]["text"], "**Hello** world")
        self.assertNotIn("tag_spans", payload["notes"][0])

    def test_load_notes_persists_backup_restore_immediately(self):
        app = self._stub_app()
        payload = {
            "next_id": 8,
            "last_active_note_id": 7,
            "notes": [
                {
                    "id": 7,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": "Recovered note",
                },
            ],
        }

        with patch.object(app, "_load_payload_from_disk", return_value=(payload, True)):
            sticky_notes.StickyApp._load_notes(app)

        app.save_now.assert_called_once_with()
        app.schedule_save.assert_not_called()

    def test_load_notes_normalizes_legacy_format_html_immediately(self):
        app = self._stub_app()
        payload = {
            "next_id": 8,
            "last_active_note_id": 7,
            "notes": [
                {
                    "id": 7,
                    "x": 10,
                    "y": 20,
                    "width": 220,
                    "height": 180,
                    "body_height": 150,
                    "text": "<strong><em><u>Plan\n</u></em></strong>\nBody",
                },
            ],
        }

        with patch.object(app, "_load_payload_from_disk", return_value=(payload, False)):
            sticky_notes.StickyApp._load_notes(app)

        app.save_now.assert_called_once_with()
        app.schedule_save.assert_not_called()
        self.assertEqual(payload["notes"][0]["text"], "***<u>Plan</u>***\n\nBody")


class MarkdownListHelperTests(unittest.TestCase):
    def test_markdown_list_continuation_handles_blockquoted_empty_list_item(self):
        continuation, replacement = sticky_notes.markdown_list_continuation_for_line("> - ")
        self.assertIsNone(continuation)
        self.assertEqual(replacement, "> ")

    def test_markdown_list_continuation_increments_ordered_list(self):
        continuation, replacement = sticky_notes.markdown_list_continuation_for_line("9) step")
        self.assertEqual(continuation, "\n10) ")
        self.assertIsNone(replacement)

    def test_markdown_list_continuation_increments_ordered_task_list(self):
        continuation, replacement = sticky_notes.markdown_list_continuation_for_line("  9. [x] step")
        self.assertEqual(continuation, "\n  10. [ ] ")
        self.assertIsNone(replacement)


class SingleInstanceCoordinatorTests(unittest.TestCase):
    def test_primary_lock_targets_first_byte_even_when_lock_file_already_exists(self):
        coordinator = sticky_notes.SingleInstanceCoordinator(Path(tempfile.gettempdir()))
        lock_file = unittest.mock.Mock()
        lock_file.fileno.return_value = 123
        listener_socket = unittest.mock.Mock()
        listener_socket.getsockname.return_value = (sticky_notes.INSTANCE_SIGNAL_HOST, 54321)
        call_order = []
        real_open = Path.open
        real_stat = Path.stat

        def record_seek(offset, *_args):
            call_order.append(f"seek:{offset}")

        def record_locking(_fileno, _mode, _length):
            call_order.append("locking")

        def fake_open(path_obj, *args, **kwargs):
            if path_obj == coordinator.lock_path:
                return lock_file
            return real_open(path_obj, *args, **kwargs)

        def fake_stat(path_obj):
            if path_obj == coordinator.lock_path:
                return SimpleNamespace(st_size=1, st_mode=0o100666)
            return real_stat(path_obj)

        lock_file.seek.side_effect = record_seek

        with (
            patch.object(Path, "open", fake_open),
            patch.object(Path, "stat", fake_stat),
            patch.object(sticky_notes.socket, "socket", return_value=listener_socket),
            patch.object(sticky_notes.msvcrt, "locking", side_effect=record_locking),
            patch.object(coordinator, "_write_state_file"),
            patch.object(sticky_notes.threading, "Thread") as thread_cls,
        ):
            thread_cls.return_value = unittest.mock.Mock()
            self.assertTrue(coordinator.try_acquire_primary())

        self.assertEqual(call_order[:2], ["seek:0", "locking"])

    def test_secondary_launch_signals_existing_primary_instance(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            primary = sticky_notes.SingleInstanceCoordinator(Path(temp_dir))
            secondary = sticky_notes.SingleInstanceCoordinator(Path(temp_dir))
            try:
                self.assertTrue(primary.try_acquire_primary())
                self.assertTrue(secondary.signal_existing_instance())

                deadline = time.monotonic() + 2.0
                command = None
                while time.monotonic() < deadline:
                    command = primary.next_command()
                    if command is not None:
                        break
                    time.sleep(0.05)
                self.assertEqual(command, "activate")
            finally:
                secondary.close()
                primary.close()


class StickyAppResidentModeTests(unittest.TestCase):
    @staticmethod
    def _load_one_synthetic_note(app):
        app.create_note(
            note_id=7,
            x=125,
            y=145,
            width=345,
            body_height=225,
            text_value="Synthetic resident test note",
            from_load=True,
        )

    def test_resident_start_keeps_loaded_note_hidden_through_visibility_ticks(self):
        harness = StickyAppHarness(
            sticky_notes,
            resident=True,
            load_notes=self._load_one_synthetic_note,
        )
        with harness as app:
            note = app.notes[7]
            self.assertTrue(note.resident_hidden)
            self.assertEqual(note.window.state(), "withdrawn")
            self.assertEqual(note.window.winfo_viewable(), 0)

            for _index in range(5):
                app._minimize_guard_tick()

            self.assertTrue(note.resident_hidden)
            self.assertEqual(note.window.state(), "withdrawn")
            self.assertEqual(note.window.winfo_viewable(), 0)
            snapshot = note.snapshot()
            self.assertEqual(
                (snapshot["x"], snapshot["y"], snapshot["width"], snapshot["body_height"]),
                (125, 145, 345, 225),
            )

    def test_show_notes_command_reveals_resident_notes(self):
        harness = StickyAppHarness(
            sticky_notes,
            resident=True,
            load_notes=self._load_one_synthetic_note,
        )
        with harness as app:
            note = app.notes[7]
            app._dispatch_runtime_command(sticky_notes.RUNTIME_COMMAND_SHOW_NOTES)
            app.root.update_idletasks()
            app.root.update()

            self.assertFalse(note.resident_hidden)
            self.assertNotEqual(note.window.state(), "withdrawn")

    def test_resident_start_with_no_active_notes_creates_no_blank_note(self):
        with StickyAppHarness(sticky_notes, resident=True) as app:
            self.assertEqual(app.notes, {})
            self.assertFalse(app._create_notes_resident_hidden)

    def test_new_note_command_does_not_reveal_existing_resident_notes(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        existing = SimpleNamespace(reveal_from_resident=unittest.mock.Mock())
        app.notes = {7: existing}
        app.create_note = unittest.mock.Mock()

        sticky_notes.StickyApp._dispatch_runtime_command(app, sticky_notes.RUNTIME_COMMAND_NEW_NOTE)

        app.create_note.assert_called_once_with()
        existing.reveal_from_resident.assert_not_called()


class StickyAppSingleInstanceTests(unittest.TestCase):
    def test_mark_note_active_promotes_selected_note_after_sibling_cleanup(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        call_order: list[str] = []
        active_note = SimpleNamespace(
            note_id=1,
            _promote_for_activation=unittest.mock.Mock(side_effect=lambda: call_order.append("promote")),
            _cancel_pending_focus_work=unittest.mock.Mock(),
            hide_controls=unittest.mock.Mock(),
        )
        other_note = SimpleNamespace(
            note_id=2,
            _promote_for_activation=unittest.mock.Mock(),
            _cancel_pending_focus_work=unittest.mock.Mock(side_effect=lambda: call_order.append("cancel")),
            hide_controls=unittest.mock.Mock(side_effect=lambda: call_order.append("hide")),
        )
        app.notes = {1: active_note, 2: other_note}

        sticky_notes.StickyApp.mark_note_active(app, 1)

        self.assertEqual(app.last_active_note_id, 1)
        other_note._cancel_pending_focus_work.assert_called_once_with()
        other_note.hide_controls.assert_called_once_with()
        active_note._promote_for_activation.assert_called_once_with()
        other_note._promote_for_activation.assert_not_called()
        self.assertEqual(call_order, ["cancel", "hide", "promote"])

    def test_minimize_guard_uses_passive_visibility_repair_for_transient_desktop_tick(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = 0
        note_a = SimpleNamespace(ensure_visible=unittest.mock.Mock())
        note_b = SimpleNamespace(ensure_visible=unittest.mock.Mock())
        app.notes = {1: note_a, 2: note_b}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note_a.ensure_visible.assert_called_once_with(desktop_mode=True, allow_z_order_repair=False)
        note_b.ensure_visible.assert_called_once_with(desktop_mode=True, allow_z_order_repair=False)
        app.root.after.assert_called_once_with(
            sticky_notes.MINIMIZE_GUARD_INTERVAL_MS,
            app._minimize_guard_tick,
        )
        self.assertEqual(app.minimize_guard_after_id, "after#guard")
        self.assertEqual(app.desktop_shell_recovery_streak, 1)

    def test_minimize_guard_allows_z_order_repair_after_stable_desktop_shell(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED - 1
        note_a = SimpleNamespace(
            ensure_visible=unittest.mock.Mock(),
            needs_desktop_shell_z_order_repair=unittest.mock.Mock(return_value=True),
        )
        note_b = SimpleNamespace(
            ensure_visible=unittest.mock.Mock(),
            needs_desktop_shell_z_order_repair=unittest.mock.Mock(return_value=True),
        )
        app.notes = {1: note_a, 2: note_b}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note_a.ensure_visible.assert_called_once_with(desktop_mode=True, allow_z_order_repair=True)
        note_b.ensure_visible.assert_called_once_with(desktop_mode=True, allow_z_order_repair=True)
        note_a.needs_desktop_shell_z_order_repair.assert_called_once_with()
        note_b.needs_desktop_shell_z_order_repair.assert_called_once_with()
        self.assertEqual(
            app.desktop_shell_recovery_streak,
            sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED,
        )

    def test_minimize_guard_keeps_stable_desktop_passive_for_uncovered_notes(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED - 1
        note = SimpleNamespace(
            ensure_visible=unittest.mock.Mock(),
            needs_desktop_shell_z_order_repair=unittest.mock.Mock(return_value=False),
        )
        app.notes = {1: note}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=True):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note.needs_desktop_shell_z_order_repair.assert_called_once_with()
        note.ensure_visible.assert_called_once_with(desktop_mode=True, allow_z_order_repair=False)

    def test_minimize_guard_resets_desktop_recovery_streak_on_non_desktop_foreground(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED
        note = SimpleNamespace(ensure_visible=unittest.mock.Mock())
        app.notes = {1: note}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        self.assertEqual(app.desktop_shell_recovery_streak, 0)

    def test_minimize_guard_uses_under_refresh_to_drop_desktop_override(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED
        note_a = SimpleNamespace(
            layer_mode="under",
            desktop_override_active=True,
            ensure_visible=unittest.mock.Mock(),
            refresh_under_layer_below_apps=unittest.mock.Mock(),
        )
        note_b = SimpleNamespace(
            layer_mode="under",
            desktop_override_active=False,
            ensure_visible=unittest.mock.Mock(),
            refresh_under_layer_below_apps=unittest.mock.Mock(),
        )
        app.notes = {1: note_a, 2: note_b}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note_a.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        note_b.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        note_a.refresh_under_layer_below_apps.assert_called_once_with()
        note_b.refresh_under_layer_below_apps.assert_called_once_with()
        self.assertEqual(app.desktop_shell_recovery_streak, 0)

    def test_minimize_guard_refreshes_under_layer_before_visibility_repair(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = sticky_notes.DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED
        call_order: list[str] = []
        note = SimpleNamespace(
            layer_mode="under",
            ensure_visible=unittest.mock.Mock(side_effect=lambda **_kwargs: call_order.append("ensure")),
            refresh_under_layer_below_apps=unittest.mock.Mock(side_effect=lambda: call_order.append("refresh")),
        )
        app.notes = {1: note}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        self.assertEqual(call_order, ["refresh", "ensure"])
        note.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        note.refresh_under_layer_below_apps.assert_called_once_with()

    def test_minimize_guard_refreshes_under_layer_below_external_foreground(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = 0
        app.foreground_inside_any_note = unittest.mock.Mock(return_value=False)
        note = SimpleNamespace(
            layer_mode="under",
            desktop_override_active=False,
            ensure_visible=unittest.mock.Mock(),
            refresh_under_layer_below_apps=unittest.mock.Mock(),
        )
        app.notes = {1: note}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        note.refresh_under_layer_below_apps.assert_called_once_with()
        app.foreground_inside_any_note.assert_called_once_with()

    def test_minimize_guard_preserves_under_layer_z_order_while_note_foreground(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = 0
        app.foreground_inside_any_note = unittest.mock.Mock(return_value=True)
        note = SimpleNamespace(
            layer_mode="under",
            desktop_override_active=False,
            ensure_visible=unittest.mock.Mock(),
            refresh_under_layer_below_apps=unittest.mock.Mock(),
        )
        app.notes = {1: note}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        note.refresh_under_layer_below_apps.assert_not_called()
        app.foreground_inside_any_note.assert_called_once_with()

    def test_minimize_guard_does_not_refresh_over_layer_notes_below_foreground(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = unittest.mock.Mock()
        app.root.after.return_value = "after#guard"
        app.minimize_guard_after_id = "after#old"
        app.desktop_shell_recovery_streak = 0
        note = SimpleNamespace(
            layer_mode="over",
            desktop_override_active=False,
            ensure_visible=unittest.mock.Mock(),
            refresh_under_layer_below_apps=unittest.mock.Mock(),
        )
        app.notes = {1: note}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._minimize_guard_tick(app)

        note.ensure_visible.assert_called_once_with(desktop_mode=False, allow_z_order_repair=False)
        note.refresh_under_layer_below_apps.assert_not_called()

    def test_prepare_single_instance_coordinator_skips_new_app_when_existing_instance_is_active(self):
        coordinator = unittest.mock.Mock()
        coordinator.try_acquire_primary.return_value = False
        coordinator.signal_existing_instance.return_value = True

        with patch.object(sticky_notes, "SingleInstanceCoordinator", return_value=coordinator):
            result = sticky_notes.prepare_single_instance_coordinator(Path(tempfile.gettempdir()))

        self.assertIsNone(result)
        coordinator.signal_existing_instance.assert_called_once_with()
        coordinator.close.assert_called_once_with()

    def test_renew_existing_instance_reveals_notes_and_focuses_last_active_one(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.notes = {}
        app.closed_notes = []
        app.last_active_note_id = 2
        app.mark_note_active = sticky_notes.StickyApp.mark_note_active.__get__(app, sticky_notes.StickyApp)
        app._get_last_active_note = sticky_notes.StickyApp._get_last_active_note.__get__(app, sticky_notes.StickyApp)
        app.create_note = unittest.mock.Mock()

        note_a = SimpleNamespace(
            note_id=1,
            is_collapsed=False,
            ensure_visible=unittest.mock.Mock(),
            show_controls=unittest.mock.Mock(),
            _schedule_text_focus_force=unittest.mock.Mock(),
            hide_controls=unittest.mock.Mock(),
        )
        note_b = SimpleNamespace(
            note_id=2,
            is_collapsed=False,
            ensure_visible=unittest.mock.Mock(),
            show_controls=unittest.mock.Mock(),
            _schedule_text_focus_force=unittest.mock.Mock(),
            hide_controls=unittest.mock.Mock(),
        )
        app.notes = {1: note_a, 2: note_b}

        with patch.object(sticky_notes, "desktop_shell_is_foreground", return_value=False):
            sticky_notes.StickyApp._renew_existing_instance(app)

        note_a.ensure_visible.assert_called_once_with(desktop_mode=False)
        note_b.ensure_visible.assert_called_once_with(desktop_mode=False)
        note_a.show_controls.assert_not_called()
        note_a.hide_controls.assert_called_once_with()
        note_b.show_controls.assert_called_once_with()
        note_b._schedule_text_focus_force.assert_called_once_with()

    def test_main_returns_without_creating_app_when_existing_instance_was_signaled(self):
        with (
            patch.object(sticky_notes, "prepare_single_instance_coordinator", return_value=None),
            patch.object(sticky_notes, "StickyApp") as sticky_app_cls,
        ):
            sticky_notes.main()

        sticky_app_cls.assert_not_called()

    def test_main_creates_app_with_primary_instance_coordinator(self):
        instance_coordinator = object()
        app = unittest.mock.Mock()
        with (
            patch.object(sticky_notes, "prepare_single_instance_coordinator", return_value=instance_coordinator),
            patch.object(sticky_notes, "StickyApp", return_value=app) as sticky_app_cls,
        ):
            sticky_notes.main()

        sticky_app_cls.assert_called_once_with(instance_coordinator=instance_coordinator, resident=False)
        app.run.assert_called_once_with()

    def test_main_passes_resident_mode_only_when_requested(self):
        instance_coordinator = object()
        app = unittest.mock.Mock()
        with (
            patch.object(sticky_notes, "prepare_single_instance_coordinator", return_value=instance_coordinator),
            patch.object(sticky_notes, "StickyApp", return_value=app) as sticky_app_cls,
        ):
            sticky_notes.main(["--resident"])

        sticky_app_cls.assert_called_once_with(instance_coordinator=instance_coordinator, resident=True)
        app.run.assert_called_once_with()


class TrayAndExitLifecycleTests(unittest.TestCase):
    class FakeTrayIcon:
        def __init__(self, *, fail_before_ready=False):
            self.fail_before_ready = fail_before_ready
            self.visible = False
            self.run_count = 0
            self.stop_count = 0
            self.stopped = sticky_notes.threading.Event()

        def run(self, setup=None):
            self.run_count += 1
            if self.fail_before_ready:
                raise RuntimeError("backend failed")
            if setup is not None:
                setup(self)
            self.stopped.wait(2.0)

        def stop(self):
            self.stop_count += 1
            self.stopped.set()

    def test_tray_icon_image_is_visible_centered_and_antialiased(self):
        image = sticky_notes.create_tray_icon_image()
        if image is None:
            self.skipTest("Pillow tray rendering is unavailable")

        self.assertEqual(image.mode, "RGBA")
        self.assertEqual(image.size, (sticky_notes.TRAY_ICON_SIZE, sticky_notes.TRAY_ICON_SIZE))
        alpha = image.getchannel("A")
        bbox = alpha.getbbox()
        self.assertIsNotNone(bbox)
        self.assertGreater(len(set(alpha.getdata())), 2)
        left, top, right, bottom = bbox
        self.assertLessEqual(abs(left - (sticky_notes.TRAY_ICON_SIZE - right)), 2)
        self.assertLessEqual(abs(top - (sticky_notes.TRAY_ICON_SIZE - bottom)), 3)

    def test_tray_controller_builds_exact_menu_and_callbacks_only_emit_commands(self):
        commands = []
        controller = sticky_notes.SystemTrayController(commands.append)
        icon = controller._create_icon()

        self.assertEqual(icon.name, sticky_notes.APP_NAME)
        self.assertEqual(icon.title, sticky_notes.APP_NAME)
        self.assertEqual(
            tuple(item.text for item in icon.menu.items if item is not sticky_notes.pystray.Menu.SEPARATOR),
            ("Show notes", "New note", "Bin...", "Exit"),
        )
        self.assertIs(icon.menu.items[3], sticky_notes.pystray.Menu.SEPARATOR)
        self.assertTrue(all(item.enabled for item in (icon.menu.items[0], icon.menu.items[1], icon.menu.items[2], icon.menu.items[4])))

        workers = [
            sticky_notes.threading.Thread(target=lambda item=item: item(icon))
            for item in (icon.menu.items[0], icon.menu.items[1], icon.menu.items[2], icon.menu.items[4])
        ]
        for worker in workers:
            worker.start()
            worker.join(timeout=2.0)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(commands, [
            sticky_notes.RUNTIME_COMMAND_SHOW_NOTES,
            sticky_notes.RUNTIME_COMMAND_NEW_NOTE,
            sticky_notes.RUNTIME_COMMAND_SHOW_BIN,
            sticky_notes.RUNTIME_COMMAND_EXIT,
        ])

    def test_tray_primary_activation_dispatches_show_notes_only(self):
        commands = []
        controller = sticky_notes.SystemTrayController(commands.append)
        icon = controller._create_icon()

        default_items = [item for item in icon.menu.items if item.default]
        self.assertEqual(tuple(item.text for item in default_items), ("Show notes",))

        icon.menu(icon)

        self.assertEqual(commands, [sticky_notes.RUNTIME_COMMAND_SHOW_NOTES])

    def test_show_bin_command_reuses_one_window(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.closed_notes_bin_window = None
        bin_window = SimpleNamespace(show=unittest.mock.Mock())

        with patch.object(sticky_notes, "ClosedNotesBinWindow", return_value=bin_window) as factory:
            sticky_notes.StickyApp.show_closed_notes_bin(app)
            sticky_notes.StickyApp.show_closed_notes_bin(app)

        factory.assert_called_once_with(app)
        self.assertEqual(bin_window.show.call_count, 2)

    def test_bin_window_view_and_restore_use_selected_archive_id_and_ignore_empty_selection(self):
        bin_window = sticky_notes.ClosedNotesBinWindow.__new__(sticky_notes.ClosedNotesBinWindow)
        bin_window.entry_ids = [8, 9]
        bin_window.app = SimpleNamespace(
            open_archived_note_preview=unittest.mock.Mock(),
            dismiss_archived_note_preview=unittest.mock.Mock(),
            reopen_closed_note=unittest.mock.Mock(),
        )
        bin_window.listbox = SimpleNamespace(curselection=unittest.mock.Mock(return_value=(1,)))

        sticky_notes.ClosedNotesBinWindow.view_selected(bin_window)
        sticky_notes.ClosedNotesBinWindow.restore_selected(bin_window)
        bin_window.app.open_archived_note_preview.assert_called_once_with(9)
        bin_window.app.dismiss_archived_note_preview.assert_called_once_with()
        bin_window.app.reopen_closed_note.assert_called_once_with(9)

        bin_window.listbox.curselection.return_value = ()
        sticky_notes.ClosedNotesBinWindow.view_selected(bin_window)
        sticky_notes.ClosedNotesBinWindow.restore_selected(bin_window)
        bin_window.app.open_archived_note_preview.assert_called_once_with(9)
        bin_window.app.dismiss_archived_note_preview.assert_called_once_with()
        bin_window.app.reopen_closed_note.assert_called_once_with(9)

    def test_open_archived_preview_is_read_only_transient_and_state_neutral(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        archived = {
            "id": 41,
            "x": 120,
            "y": 140,
            "width": 360,
            "body_height": 220,
            "text": "# Archived",
            "theme_id": 2,
            "layer_mode": "under",
            "collapsed": True,
            "closed": True,
        }
        original_archive = json.loads(json.dumps(archived))
        app.closed_notes = [archived]
        app.notes = {}
        previous_preview = SimpleNamespace(destroy=unittest.mock.Mock())
        app.archived_note_preview = previous_preview
        app.next_id = 80
        app.last_active_note_id = 7
        app.schedule_save = unittest.mock.Mock()
        preview = SimpleNamespace(
            note_id=41,
            window=SimpleNamespace(focus_force=unittest.mock.Mock()),
            _enter_nonediting_preview_intent=unittest.mock.Mock(),
            _apply_visual_state=unittest.mock.Mock(),
            destroy=unittest.mock.Mock(),
        )

        with (
            patch.object(sticky_notes, "clamp_to_bounds", return_value=(120, 140)),
            patch.object(sticky_notes, "StickyNoteWindow", return_value=preview) as note_factory,
            patch.object(sticky_notes.StickyApp, "_repair_new_note_visibility_for_activation") as repair,
        ):
            result = sticky_notes.StickyApp.open_archived_note_preview(app, 41)

        self.assertIs(result, preview)
        self.assertIs(app.archived_note_preview, preview)
        previous_preview.destroy.assert_called_once_with()
        kwargs = note_factory.call_args.kwargs
        self.assertTrue(kwargs["read_only"])
        self.assertFalse(kwargs["is_collapsed"])
        self.assertEqual(kwargs["layer_mode"], "over")
        self.assertEqual(kwargs["text_value"], "# Archived")
        repair.assert_called_once_with(preview)
        preview.window.focus_force.assert_called_once_with()
        self.assertEqual(app.closed_notes, [original_archive])
        self.assertEqual(app.notes, {})
        self.assertEqual(app.next_id, 80)
        self.assertEqual(app.last_active_note_id, 7)
        app.schedule_save.assert_not_called()

    def test_tray_controller_uses_daemon_worker_and_stops_idempotently(self):
        fake_icon = self.FakeTrayIcon()
        controller = sticky_notes.SystemTrayController(
            unittest.mock.Mock(),
            icon_factory=lambda _callback: fake_icon,
            ready_timeout_seconds=1.0,
        )

        controller.start()
        first_thread = controller._thread
        controller.start()

        self.assertIsNotNone(first_thread)
        self.assertTrue(first_thread.daemon)
        self.assertEqual(fake_icon.run_count, 1)
        self.assertTrue(fake_icon.visible)
        self.assertTrue(controller.stop())
        self.assertTrue(controller.stop())
        self.assertEqual(fake_icon.stop_count, 1)
        self.assertFalse(first_thread.is_alive())

    def test_tray_controller_surfaces_backend_failure_without_leaking_worker(self):
        fake_icon = self.FakeTrayIcon(fail_before_ready=True)
        controller = sticky_notes.SystemTrayController(
            unittest.mock.Mock(),
            icon_factory=lambda _callback: fake_icon,
            ready_timeout_seconds=1.0,
        )

        with self.assertRaises(RuntimeError):
            controller.start()

        self.assertTrue(controller.stop())
        if controller._thread is not None:
            self.assertFalse(controller._thread.is_alive())

    @staticmethod
    def _exit_app_stub():
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.exit_requested = False
        app.exit_save_committed = False
        app.root = SimpleNamespace(quit=unittest.mock.Mock())
        app.flush_pending_save = unittest.mock.Mock(return_value=True)
        app._show_exit_save_error = unittest.mock.Mock()
        return app

    def test_request_exit_commits_before_quit_and_is_idempotent(self):
        app = self._exit_app_stub()
        calls = []
        app.flush_pending_save.side_effect = lambda **_kwargs: calls.append("save") or True
        app.root.quit.side_effect = lambda: calls.append("quit")

        self.assertTrue(sticky_notes.StickyApp.request_exit(app, reason="tray-menu"))
        self.assertFalse(sticky_notes.StickyApp.request_exit(app, reason="duplicate"))

        self.assertEqual(calls, ["save", "quit"])
        app.flush_pending_save.assert_called_once_with(reason="tray-menu")
        app._show_exit_save_error.assert_not_called()
        self.assertTrue(app.exit_save_committed)

    def test_request_exit_save_failure_stays_running_uses_fixed_message_and_can_retry(self):
        app = self._exit_app_stub()
        app.flush_pending_save.side_effect = [False, True]

        self.assertFalse(sticky_notes.StickyApp.request_exit(app, reason="tray-menu"))

        app.root.quit.assert_not_called()
        app._show_exit_save_error.assert_called_once_with()
        self.assertNotIn("notes.json", sticky_notes.EXIT_SAVE_ERROR_MESSAGE)
        self.assertNotIn(str(REPO_ROOT), sticky_notes.EXIT_SAVE_ERROR_MESSAGE)
        self.assertFalse(app.exit_requested)
        self.assertFalse(app.exit_save_committed)

        self.assertTrue(sticky_notes.StickyApp.request_exit(app, reason="retry"))
        app.root.quit.assert_called_once_with()

    def test_runtime_command_poll_drains_tray_without_coordinator_and_reschedules(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.tray_command_queue = sticky_notes.queue.SimpleQueue()
        app.tray_command_queue.put(sticky_notes.RUNTIME_COMMAND_EXIT)
        app.instance_coordinator = None
        app.runtime_command_after_id = "old"
        app.exit_requested = False
        app.root = SimpleNamespace(after=unittest.mock.Mock(return_value="next"))
        app.request_exit = unittest.mock.Mock(return_value=False)

        sticky_notes.StickyApp._poll_runtime_commands(app)

        app.request_exit.assert_called_once_with(reason="tray-menu")
        app.root.after.assert_called_once_with(
            sticky_notes.INSTANCE_COMMAND_POLL_MS,
            app._poll_runtime_commands,
        )
        self.assertEqual(app.runtime_command_after_id, "next")

    def test_runtime_command_dispatch_routes_new_note_and_bin_on_tk_thread(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.create_note = unittest.mock.Mock()
        app.show_closed_notes_bin = unittest.mock.Mock()
        app._renew_existing_instance = unittest.mock.Mock()

        sticky_notes.StickyApp._dispatch_runtime_command(app, sticky_notes.RUNTIME_COMMAND_NEW_NOTE)
        sticky_notes.StickyApp._dispatch_runtime_command(app, sticky_notes.RUNTIME_COMMAND_SHOW_BIN)
        sticky_notes.StickyApp._dispatch_runtime_command(app, sticky_notes.RUNTIME_COMMAND_SHOW_NOTES)

        app.create_note.assert_called_once_with()
        app.show_closed_notes_bin.assert_called_once_with()
        app._renew_existing_instance.assert_called_once_with()

    def test_final_note_close_archives_note_and_keeps_tray_process_running(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        snapshot = {"id": 7, "text": "kept in bin"}
        note = SimpleNamespace(note_id=7, snapshot=unittest.mock.Mock(return_value=snapshot), destroy=unittest.mock.Mock())
        app.notes = {7: note}
        app.last_active_note_id = 7
        app._store_closed_note_snapshot = unittest.mock.Mock()
        app.schedule_save = unittest.mock.Mock()
        app.request_exit = unittest.mock.Mock()

        sticky_notes.StickyApp.remove_note(app, 7)

        self.assertEqual(app.notes, {})
        self.assertIsNone(app.last_active_note_id)
        app._store_closed_note_snapshot.assert_called_once_with(snapshot)
        note.destroy.assert_called_once_with()
        app.schedule_save.assert_called_once_with()
        app.request_exit.assert_not_called()

    def test_multi_note_close_still_archives_only_selected_note(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        closed = SimpleNamespace(
            note_id=1,
            snapshot=unittest.mock.Mock(return_value={"id": 1, "text": "kept in archive"}),
            destroy=unittest.mock.Mock(),
        )
        survivor = SimpleNamespace(note_id=2)
        app.notes = {1: closed, 2: survivor}
        app.last_active_note_id = 1
        app._store_closed_note_snapshot = unittest.mock.Mock()
        app.schedule_save = unittest.mock.Mock()
        app.request_exit = unittest.mock.Mock()

        sticky_notes.StickyApp.remove_note(app, 1)

        self.assertEqual(app.notes, {2: survivor})
        self.assertIsNone(app.last_active_note_id)
        app._store_closed_note_snapshot.assert_called_once_with({"id": 1, "text": "kept in archive"})
        closed.destroy.assert_called_once_with()
        app.schedule_save.assert_called_once_with()
        app.request_exit.assert_not_called()

    def test_run_exception_still_stops_tray_and_closes_instance(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = SimpleNamespace(
            mainloop=unittest.mock.Mock(side_effect=RuntimeError("loop failed")),
            after_cancel=unittest.mock.Mock(),
        )
        app.flush_pending_save = unittest.mock.Mock(return_value=True)
        app.exit_save_committed = False
        app.runtime_command_after_id = "after-runtime"
        app.tray_icon = SimpleNamespace(start=unittest.mock.Mock(), stop=unittest.mock.Mock(return_value=True))
        app._show_tray_start_error = unittest.mock.Mock()
        coordinator = SimpleNamespace(close=unittest.mock.Mock())
        app.instance_coordinator = coordinator

        with self.assertRaisesRegex(RuntimeError, "loop failed"):
            sticky_notes.StickyApp.run(app)

        app.flush_pending_save.assert_called_once_with(reason="run-finally")
        app.root.after_cancel.assert_called_once_with("after-runtime")
        app.tray_icon.stop.assert_called_once_with()
        coordinator.close.assert_called_once_with()
        self.assertIsNone(app.instance_coordinator)


class NonBlockingNotificationTests(unittest.TestCase):
    """The error channel must never be able to hold the process open."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_path = Path(self._tmp.name) / "ghoststicky.log"
        patcher = patch.object(sticky_notes, "APP_LOG_PATH", self.log_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        RECORDED_BANNERS.clear()
        self.addCleanup(RECORDED_BANNERS.clear)

    @staticmethod
    def _notify_app_stub(tray_icon=None, root=None):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.tray_icon = tray_icon
        app.root = root
        app.last_notified_message = None
        return app

    def _log_lines(self):
        if not self.log_path.exists():
            return []
        return [line for line in self.log_path.read_text(encoding="utf-8").splitlines() if line]

    def test_log_event_appends_one_tab_separated_line(self):
        self.assertTrue(sticky_notes.log_event("unit", "first  message\nsecond half"))
        self.assertTrue(sticky_notes.log_event("unit", "another"))

        lines = self._log_lines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            timestamp, site, message = line.split("\t")
            self.assertEqual(site, "unit")
            time.strptime(timestamp, "%Y-%m-%dT%H:%M:%S")
        # Newlines are folded so one event can never become two log records.
        self.assertEqual(lines[0].split("\t")[2], "first message second half")

    def test_log_event_truncates_and_never_raises(self):
        self.assertTrue(sticky_notes.log_event("unit", "x" * 5000))
        self.assertLessEqual(
            len(self._log_lines()[0].split("\t")[2]),
            sticky_notes.MAX_LOG_MESSAGE_CHARS,
        )

        # A log that cannot be written must not become a second failure. Pointing
        # the path at a directory makes the open fail for real rather than by mock.
        directory_path = Path(self._tmp.name) / "as-a-directory"
        directory_path.mkdir()
        with patch.object(sticky_notes, "APP_LOG_PATH", directory_path):
            self.assertFalse(sticky_notes.log_event("unit", "unwritable"))

    def test_notify_user_prefers_the_tray_balloon(self):
        balloon = unittest.mock.Mock(return_value=True)
        app = self._notify_app_stub(tray_icon=SimpleNamespace(notify=balloon))

        channel = sticky_notes.StickyApp._notify_user(app, "import", "Import failed: boom")

        self.assertEqual(channel, "tray")
        balloon.assert_called_once_with("Import failed: boom")
        self.assertEqual(app.last_notified_message, {"site": "import", "message": "Import failed: boom"})
        self.assertEqual(RECORDED_BANNERS, [])
        self.assertIn("Import failed: boom", self._log_lines()[0])

    def test_notify_user_falls_back_to_banner_when_the_tray_is_gone(self):
        # This is the startup case: the tray is the thing that failed, so it
        # cannot carry its own error report.
        after = unittest.mock.Mock(return_value="after-id")
        app = self._notify_app_stub(
            tray_icon=SimpleNamespace(notify=unittest.mock.Mock(return_value=False)),
            root=SimpleNamespace(after=after),
        )

        channel = sticky_notes.StickyApp._notify_user(app, "tray-start", sticky_notes.TRAY_START_ERROR_MESSAGE)

        self.assertEqual(channel, "banner")
        delay, callback = after.call_args.args
        # Deferred, not immediate: the failure can arrive before mainloop() runs.
        self.assertEqual(delay, 0)
        callback()
        self.assertEqual(RECORDED_BANNERS, [sticky_notes.TRAY_START_ERROR_MESSAGE])

    def test_notify_user_falls_back_to_the_log_when_no_surface_exists(self):
        app = self._notify_app_stub(tray_icon=None, root=None)

        channel = sticky_notes.StickyApp._notify_user(app, "exit-save", sticky_notes.EXIT_SAVE_ERROR_MESSAGE)

        self.assertEqual(channel, "log")
        self.assertEqual(RECORDED_BANNERS, [])
        self.assertIn(sticky_notes.EXIT_SAVE_ERROR_MESSAGE.split(",")[0], self._log_lines()[0])

    def test_notify_user_survives_a_raising_tray_backend(self):
        raiser = unittest.mock.Mock(side_effect=RuntimeError("balloon backend died"))
        app = self._notify_app_stub(
            tray_icon=SimpleNamespace(notify=raiser),
            root=SimpleNamespace(after=unittest.mock.Mock(return_value="after-id")),
        )

        channel = sticky_notes.StickyApp._notify_user(app, "import", "Import failed: boom")

        self.assertEqual(channel, "banner")
        self.assertTrue(any("balloon backend died" in line for line in self._log_lines()))

    def test_tray_start_error_reports_the_fixed_message_without_a_dialog(self):
        balloon = unittest.mock.Mock(return_value=True)
        app = self._notify_app_stub(tray_icon=SimpleNamespace(notify=balloon))

        sticky_notes.StickyApp._show_tray_start_error(app)

        balloon.assert_called_once_with(sticky_notes.TRAY_START_ERROR_MESSAGE)
        self.assertEqual(app.last_notified_message["site"], "tray-start")

    def test_exit_save_error_reports_the_fixed_message_without_a_dialog(self):
        balloon = unittest.mock.Mock(return_value=True)
        app = self._notify_app_stub(tray_icon=SimpleNamespace(notify=balloon))

        sticky_notes.StickyApp._show_exit_save_error(app)

        balloon.assert_called_once_with(sticky_notes.EXIT_SAVE_ERROR_MESSAGE)
        self.assertEqual(app.last_notified_message["site"], "exit-save")

    def test_tray_start_failure_does_not_block_the_event_loop_from_starting(self):
        # The regression that mattered: start() raising used to open a modal
        # before mainloop(), so the notes never appeared at all.
        order = []
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.root = SimpleNamespace(
            mainloop=unittest.mock.Mock(side_effect=lambda: order.append("mainloop")),
            after=unittest.mock.Mock(side_effect=lambda *_a: order.append("banner-scheduled") or "after-id"),
            after_cancel=unittest.mock.Mock(),
        )
        app.tray_icon = SimpleNamespace(
            start=unittest.mock.Mock(side_effect=RuntimeError("no tray backend")),
            notify=unittest.mock.Mock(return_value=False),
            stop=unittest.mock.Mock(return_value=True),
        )
        app.flush_pending_save = unittest.mock.Mock(return_value=True)
        app.exit_save_committed = True
        app.runtime_command_after_id = None
        app.instance_coordinator = None
        app.last_notified_message = None

        sticky_notes.StickyApp.run(app)

        self.assertEqual(order, ["banner-scheduled", "mainloop"])
        app.root.mainloop.assert_called_once_with()
        self.assertEqual(app.last_notified_message["message"], sticky_notes.TRAY_START_ERROR_MESSAGE)
        self.assertTrue(any("no tray backend" in line for line in self._log_lines()))

    def test_failed_save_barrier_is_recorded_in_the_log(self):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app.save_after_id = None
        app.save_now = unittest.mock.Mock(side_effect=OSError("disk full"))

        self.assertFalse(sticky_notes.StickyApp.flush_pending_save(app, reason="run-finally"))

        self.assertEqual(app.last_save_barrier_error["reason"], "run-finally")
        self.assertTrue(any("disk full" in line for line in self._log_lines()))

    def test_tray_controller_notify_reports_unavailable_instead_of_raising(self):
        controller = sticky_notes.SystemTrayController(unittest.mock.Mock())

        # Never started: there is no icon, so the caller must be told to fall back.
        self.assertFalse(controller.notify("anything"))

        icon = SimpleNamespace(notify=unittest.mock.Mock())
        controller._icon = icon
        controller._thread = SimpleNamespace(is_alive=lambda: False)
        # A dead backend thread is not a usable surface either.
        self.assertFalse(controller.notify("anything"))
        icon.notify.assert_not_called()

        controller._thread = SimpleNamespace(is_alive=lambda: True)
        self.assertTrue(controller.notify("hello"))
        icon.notify.assert_called_once_with("hello", sticky_notes.APP_NAME)

        icon.notify.side_effect = RuntimeError("backend refused")
        self.assertFalse(controller.notify("hello again"))

    def test_notification_banner_contains_no_blocking_call(self):
        # The banner is the one surface the suite does not build for real, because
        # building it would put a window on the owner's screen. This reads the
        # shipped source instead and fails if a blocking call ever appears in it.
        tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"), filename=str(MODULE_PATH))
        builder = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_build_notification_banner":
                builder = node
                break
        self.assertIsNotNone(builder, "_build_notification_banner is missing from the app source")

        blocking_names = {"grab_set", "grab_set_global", "wait_window", "wait_visibility", "mainloop", "focus_force"}
        found = set()
        for node in ast.walk(builder):
            if isinstance(node, ast.Attribute) and node.attr in blocking_names:
                found.add(node.attr)
            if isinstance(node, ast.Name) and node.id in blocking_names:
                found.add(node.id)

        self.assertEqual(found, set())

    def _prompt_app_stub(self, **attrs):
        app = sticky_notes.StickyApp.__new__(sticky_notes.StickyApp)
        app._dialog_parent = unittest.mock.Mock(return_value="parent-window")
        app.last_notified_message = None
        for name, value in attrs.items():
            setattr(app, name, value)
        return app

    def test_import_failure_reports_instead_of_swallowing(self):
        # Deleting the modal must not have deleted the report with it. An except
        # branch that swallows in silence would still satisfy every "no
        # messagebox" gauge, so each rewritten handler is checked here for the
        # call it is now supposed to make.
        app = self._prompt_app_stub(
            import_from_path=unittest.mock.Mock(side_effect=ValueError("boom")),
        )
        with patch.object(sticky_notes.filedialog, "askopenfilename", return_value="C:/tmp/x.md"):
            with patch.object(sticky_notes.StickyApp, "_notify_user") as notify_mock:
                self.assertEqual(sticky_notes.StickyApp.prompt_import_from_file(app), 0)

        notify_mock.assert_called_once_with("import", "Import failed: boom")

    def test_export_note_failure_reports_instead_of_swallowing(self):
        note = SimpleNamespace(note_id=7, window="note-window")
        app = self._prompt_app_stub(
            export_note_to_path=unittest.mock.Mock(side_effect=OSError("no space")),
        )
        with patch.object(sticky_notes.filedialog, "asksaveasfilename", return_value="C:/tmp/x.md"):
            with patch.object(sticky_notes.StickyApp, "_notify_user") as notify_mock:
                self.assertIsNone(sticky_notes.StickyApp.prompt_export_note(app, note))

        notify_mock.assert_called_once_with("export-note", "Export failed: no space")

    def test_export_all_failure_reports_instead_of_swallowing(self):
        app = self._prompt_app_stub(
            export_all_notes_to_path=unittest.mock.Mock(side_effect=OSError("no space")),
        )
        with patch.object(sticky_notes.filedialog, "asksaveasfilename", return_value="C:/tmp/all.json"):
            with patch.object(sticky_notes.StickyApp, "_notify_user") as notify_mock:
                self.assertIsNone(sticky_notes.StickyApp.prompt_export_all_notes(app))

        notify_mock.assert_called_once_with("export-all", "Export failed: no space")

    def test_restore_failure_reports_instead_of_swallowing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            backup_path = Path(tmp_dir) / "present-backup.json"
            backup_path.write_text("{}", encoding="utf-8")
            app = self._prompt_app_stub(
                backup_path=backup_path,
                restore_from_backup_copy=unittest.mock.Mock(side_effect=ValueError("corrupt")),
            )
            with patch.object(sticky_notes.messagebox, "askyesno", return_value=True):
                with patch.object(sticky_notes.StickyApp, "_notify_user") as notify_mock:
                    self.assertEqual(sticky_notes.StickyApp.prompt_restore_backup_copy(app), 0)

        notify_mock.assert_called_once_with("restore-backup", "Restore failed: corrupt")

    def test_declining_the_restore_confirmation_changes_nothing(self):
        # The one surviving dialog is a gate, so its "no" answer has to stop the
        # destructive call without reporting an error that never happened.
        with tempfile.TemporaryDirectory() as tmp_dir:
            backup_path = Path(tmp_dir) / "present-backup.json"
            backup_path.write_text("{}", encoding="utf-8")
            restore = unittest.mock.Mock()
            app = self._prompt_app_stub(backup_path=backup_path, restore_from_backup_copy=restore)
            with patch.object(sticky_notes.messagebox, "askyesno", return_value=False):
                with patch.object(sticky_notes.StickyApp, "_notify_user") as notify_mock:
                    self.assertEqual(sticky_notes.StickyApp.prompt_restore_backup_copy(app), 0)

        restore.assert_not_called()
        notify_mock.assert_not_called()

    def test_blocking_dialog_guard_is_active_for_this_module(self):
        # Proves the guard can fail on the bad shape. Without this, a guard that
        # has only ever stayed quiet would be indistinguishable from no guard.
        with self.assertRaises(AssertionError) as caught:
            sticky_notes.messagebox.showerror("title", "body")
        self.assertIn("without a patch", str(caught.exception))

        with self.assertRaises(AssertionError):
            sticky_notes.filedialog.askopenfilename()


if __name__ == "__main__":
    unittest.main()
