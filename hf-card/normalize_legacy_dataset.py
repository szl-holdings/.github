"""Offline repair proposal for the exact legacy dataset namespace-prefix shape.

Pure bytes-in/bytes-out; no source fetching, rights inference, publishing or
filesystem effects. This intentionally refuses anything outside the reviewed
classifier-only prefix followed by a licensed dataset card.
"""
from __future__ import annotations

import json

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import AliasToken, AnchorToken, DirectiveToken, TagToken


MAX_CARD = 1024 * 1024
MAX_HEADER = 64 * 1024
MAX_TAGS = 256
CLASSIFIERS = {"szl-kind:corpus", "szl-kind:evidence"}


class NormalizationError(ValueError):
    """A card requires manual review; never return a partial repair."""


class _StrictLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    if not isinstance(node, MappingNode):
        raise NormalizationError("INVALID_MAPPING")
    result = {}
    for k, v in node.value:
        key = loader.construct_object(k, deep=True)
        if type(key) is not str or key in result or key == "<<":
            raise NormalizationError("DUPLICATE_OR_INVALID_KEY")
        result[key] = loader.construct_object(v, deep=True)
    return result


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _parse(text: str):
    if len(text.encode("utf-8")) > MAX_HEADER:
        raise NormalizationError("HEADER_TOO_LARGE")
    try:
        if any(isinstance(t, (AliasToken, AnchorToken, DirectiveToken, TagToken)) for t in yaml.scan(text)):
            raise NormalizationError("YAML_FEATURE_NOT_ADMITTED")
        result = yaml.load(text, Loader=_StrictLoader)
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError, TypeError, ValueError) as exc:
        if isinstance(exc, NormalizationError):
            raise
        raise NormalizationError("INVALID_YAML") from None
    if type(result) is not dict or not isinstance(node, MappingNode):
        raise NormalizationError("INVALID_MAPPING")
    return result, node


def _delimiter(line: str) -> bool:
    return line in ("---", "---\n", "---\r\n")


def _header(lines: list[str], offset: int):
    if offset >= len(lines) or not _delimiter(lines[offset]) or lines[offset] == "---":
        raise NormalizationError("OPENING_DELIMITER_REQUIRED")
    count = 0
    for end in range(offset + 1, len(lines)):
        if _delimiter(lines[end]):
            text = "".join(lines[offset + 1:end])
            meta, node = _parse(text)
            return end, text, meta, node
        count += len(lines[end].encode("utf-8"))
        if count > MAX_HEADER:
            raise NormalizationError("HEADER_TOO_LARGE")
    raise NormalizationError("UNTERMINATED_HEADER")


def _next_nonblank(lines: list[str], pos: int):
    while pos < len(lines) and not lines[pos].strip(" \t\r\n"):
        pos += 1
    return pos


def _license(meta):
    value = meta.get("license")
    if type(value) is not str or not value.strip() or len(value) > 256:
        raise NormalizationError("EXPLICIT_LICENSE_REQUIRED")
    return value


def _tags(meta):
    tags = meta.get("tags")
    if type(tags) is not list or len(tags) > MAX_TAGS or any(
        type(tag) is not str or not tag or len(tag) > 256 or any(c in tag for c in "\r\n")
        for tag in tags
    ):
        raise NormalizationError("INVALID_TAGS")
    if len(tags) != len(set(tags)):
        raise NormalizationError("DUPLICATE_TAG")
    return tags


def _prepend_tag(text, node, tag, newline, has_tags):
    sequence = None
    for key, value in node.value:
        if isinstance(key, ScalarNode) and key.value == "tags":
            sequence = value
    if not isinstance(sequence, SequenceNode):
        raise NormalizationError("UNSUPPORTED_TAGS_STYLE")
    mark = sequence.start_mark.index
    quoted = json.dumps(tag, ensure_ascii=True)
    if sequence.flow_style:
        if text[mark:mark + 1] != "[":
            raise NormalizationError("UNSUPPORTED_TAGS_STYLE")
        addition = quoted + (", " if has_tags else "")
        return text[:mark + 1] + addition + text[mark + 1:]
    if text[mark:mark + 1] != "-" or not has_tags:
        raise NormalizationError("UNSUPPORTED_TAGS_STYLE")
    indent = " " * sequence.start_mark.column
    if text[mark - len(indent):mark] != indent:
        raise NormalizationError("UNSUPPORTED_TAGS_STYLE")
    return text[:mark] + "- " + quoted + newline + indent + text[mark:]


def normalize_legacy_dataset_card(raw: bytes) -> bytes:
    """Return a locally reviewable single-header candidate, or raise HOLD.

    Body and the second header's unrelated bytes are unchanged. No inferred
    license, no promotion of metadata to verified rights. A valid already
    single-header card is returned unchanged.
    """
    if type(raw) is not bytes or len(raw) > MAX_CARD:
        raise NormalizationError("CARD_SIZE_OR_TYPE")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeError:
        raise NormalizationError("INVALID_UTF8") from None
    if "\x00" in text:
        raise NormalizationError("INVALID_UTF8")
    # Split on LF only so non-ASCII line separators inside the body do not
    # become delimiters; keep the exact newline bytes through re-encoding.
    parts = text.split("\n")
    lines = [s + "\n" for s in parts[:-1]] + [parts[-1]]
    first_end, _, first, _ = _header(lines, 0)
    second_start = _next_nonblank(lines, first_end + 1)
    if second_start >= len(lines) or not _delimiter(lines[second_start]):
        _license(first)
        _tags(first)
        return raw
    if set(first) not in ({"tags"}, {"tags", "license"}):
        raise NormalizationError("PREFIX_KEYS_NOT_ADMITTED")
    prefix_tags = _tags(first)
    if len(prefix_tags) != 1 or prefix_tags[0] not in CLASSIFIERS:
        raise NormalizationError("PREFIX_TAG_NOT_ADMITTED")
    tag = prefix_tags[0]
    second_end, second_text, second, node = _header(lines, second_start)
    later = _next_nonblank(lines, second_end + 1)
    if later < len(lines) and _delimiter(lines[later]):
        raise NormalizationError("AMBIGUOUS_THIRD_HEADER")
    license_value = _license(second)
    if "license" in first and _license(first) != license_value:
        raise NormalizationError("CONFLICTING_LICENSE")
    tags = _tags(second)
    if any(t.startswith("szl-kind:") and t != tag for t in tags):
        raise NormalizationError("CONFLICTING_CLASSIFIER")
    expected = dict(second)
    edited = second_text
    if tag not in tags:
        if len(tags) == MAX_TAGS:
            raise NormalizationError("INVALID_TAGS")
        newline = "\r\n" if lines[second_start].endswith("\r\n") else "\n"
        edited = _prepend_tag(second_text, node, tag, newline, bool(tags))
        expected["tags"] = [tag, *tags]
    actual, _ = _parse(edited)
    if actual != expected or _license(actual) != license_value:
        raise NormalizationError("ROUNDTRIP_MISMATCH")
    body = "".join(lines[second_end + 1:])
    candidate = lines[second_start] + edited + lines[second_end] + body
    result = candidate.encode("utf-8")
    if len(result) > MAX_CARD:
        raise NormalizationError("CARD_TOO_LARGE")
    return result
