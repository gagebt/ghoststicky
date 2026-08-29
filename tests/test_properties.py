import importlib.machinery
import importlib.util
import sys
import unittest
from pathlib import Path

from hypothesis import given, settings, strategies as st


REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "sticky_notes.pyw"
MODULE_NAME = "sticky_notes_property_subject"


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

PLAIN_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1,
    max_size=80,
).filter(lambda value: bool(value.strip()))
LINK_LABEL_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\n\x00"),
    max_size=60,
)
DESTINATION_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\n\x00"),
    min_size=1,
    max_size=60,
).filter(lambda value: bool(value.strip()))
MARKDOWNISH_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=160,
)
IMAGE_STEMS = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), min_codepoint=48, max_codepoint=122),
    min_size=1,
    max_size=24,
)
IMAGE_SUFFIXES = st.sampled_from(tuple(sorted(sticky_notes.MARKDOWN_IMAGE_SOURCE_SUFFIXES)))
IMAGE_SCHEMES = st.sampled_from(("http", "https", "file"))


@st.composite
def text_ranges(draw):
    text_value = draw(MARKDOWNISH_TEXT)
    start = draw(st.integers(min_value=0, max_value=len(text_value)))
    end = draw(st.integers(min_value=start, max_value=len(text_value)))
    return text_value, start, end


class MarkdownWrapperPropertyTests(unittest.TestCase):
    @settings(max_examples=80, deadline=None)
    @given(PLAIN_TEXT)
    def test_wrapper_preserved_edge_whitespace_round_trips(self, text_value):
        for spec in sticky_notes.MARKDOWN_WRAPPERS:
            for prefix, suffix in spec.wrapper_pairs:
                wrapped = sticky_notes._markdown_wrapper_with_preserved_edge_whitespace(
                    text_value,
                    prefix,
                    suffix,
                )
                unwrapped = sticky_notes._markdown_wrapper_inner_with_preserved_edge_whitespace(
                    wrapped,
                    prefix,
                    suffix,
                )
                self.assertEqual(unwrapped, text_value)

    @settings(max_examples=80, deadline=None)
    @given(LINK_LABEL_TEXT)
    def test_escaped_link_label_round_trips_through_inline_regex(self, label):
        escaped = sticky_notes.escape_markdown_label(label)
        self.assertEqual(sticky_notes.unescape_markdown_label(escaped), label)

        source = f"[{escaped}](https://example.com)"
        match = sticky_notes.MARKDOWN_INLINE_LINK_RE.fullmatch(source)

        self.assertIsNotNone(match)
        self.assertEqual(sticky_notes.unescape_markdown_label(match.group("label")), label)

    @settings(max_examples=80, deadline=None)
    @given(DESTINATION_TEXT)
    def test_escaped_destination_stays_inside_one_inline_link_target(self, destination):
        escaped = sticky_notes.escape_markdown_destination(destination)
        source = f"[label]({escaped})"
        match = sticky_notes.MARKDOWN_INLINE_LINK_RE.fullmatch(source)

        self.assertIsNotNone(match)
        self.assertEqual(match.group("target"), escaped)

    @settings(max_examples=80, deadline=None)
    @given(IMAGE_STEMS, IMAGE_SUFFIXES)
    def test_attachment_reference_extraction_round_trips_escaped_names(self, stem, suffix):
        filename = f"{stem} file(1){suffix}"
        escaped = sticky_notes.escape_markdown_destination(f"attachments/{filename}")
        source = f"![{sticky_notes.escape_markdown_label(stem)}]({escaped})"

        self.assertEqual(sticky_notes.markdown_attachment_names_from_text(source), {filename})


class MarkdownParserFuzzTests(unittest.TestCase):
    @settings(max_examples=120, deadline=None)
    @given(text_ranges())
    def test_surrounding_markdown_link_or_image_range_is_bounded(self, value):
        text_value, start, end = value

        result = sticky_notes.find_surrounding_markdown_link_or_image_range(text_value, start, end)

        if result is None:
            return
        match_start, match_end, replacement = result
        self.assertGreaterEqual(match_start, 0)
        self.assertGreaterEqual(match_end, match_start)
        self.assertLessEqual(match_end, len(text_value))
        self.assertIsInstance(replacement, str)

    @settings(max_examples=120, deadline=None)
    @given(MARKDOWNISH_TEXT)
    def test_multiline_unwrap_helpers_do_not_raise_on_markdownish_text(self, text_value):
        for spec in sticky_notes.MARKDOWN_WRAPPERS:
            for prefix, suffix in spec.wrapper_pairs:
                sticky_notes._unwrap_multiline_markup_text(text_value, prefix, suffix)
        sticky_notes._unwrap_multiline_link_or_image_text(text_value)

    @settings(max_examples=80, deadline=None)
    @given(IMAGE_SCHEMES, IMAGE_STEMS, IMAGE_SUFFIXES)
    def test_markdown_asset_classifiers_keep_image_sources_on_link_source_path(self, scheme, stem, suffix):
        source = f"{scheme}://example.com/{stem}{suffix}"
        self.assertTrue(sticky_notes.is_probable_markdown_image_source(source))
        self.assertTrue(sticky_notes.is_probable_markdown_link_source(source))


if __name__ == "__main__":
    unittest.main()
