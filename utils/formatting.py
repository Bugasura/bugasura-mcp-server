"""Response formatting: markdown rendering, pagination envelopes, and response sanitising."""
import html
import json
import re
from typing import Any, Optional

from config.config import (
    HTML_ESCAPED_TEXT_KEYS, JSON_TEXT_KEYS, MARKDOWN_EXTRA_LIST_KEYS, MARKDOWN_MAX_DEPTH, MARKDOWN_MAX_OPTIONS,
    REDACTED_VALUE, SECRET_NAME_PARTS, SECRET_NAME_WORDS, SECRET_RESPONSE_KEYS, TEST_DATA_NAME_FIELDS,
    TEST_DATA_TEXT_FIELDS, TEST_DATA_VALUE_FIELDS, logger,
)


# Keys stripped from the upstream response before merging "extras" into the
# pagination envelope — they either describe the envelope itself or are
# rewritten by paginated().
_PAGINATION_META_KEYS = {'total_rows', 'total', 'count', 'nrows',
                         'start_at', 'max_results', 'items', 'has_more',
                         'next_offset', 'offset'}


def _render_markdown(data: Any, title: Optional[str] = None) -> str:
    """
    Render a tool response dict as a human-readable markdown string.

    Keeps the rendering simple and generic — structured for agent readability
    rather than reproducing every upstream field. Error responses (status != 'OK')
    render as an Error block. Pagination envelopes render a summary plus the first
    page of items.
    """
    if isinstance(data, str):
        return data
    if not isinstance(data, dict):
        return f"```\n{data}\n```"

    lines: list = []
    if title:
        lines.append(f"# {title}")
        lines.append("")

    status = data.get('status')
    if status and status != 'OK':
        lines.append(f"**Status:** `{status}`")
        for k in ('error', 'error_type', 'message', 'action', 'help',
                 'step', 'instruction'):
            if k in data and data[k]:
                lines.append(f"- **{k}:** {data[k]}")
        if 'options' in data and isinstance(data['options'], list):
            options = data['options']
            shown = options[:MARKDOWN_MAX_OPTIONS]
            lines.append("")
            lines.append(f"**Options ({len(options)}{f', showing {len(shown)}' if len(shown) < len(options) else ''}):**")
            for opt in shown:
                if isinstance(opt, dict):
                    ident = (opt.get('team_id') or opt.get('project_id') or opt.get('issue_id') or opt.get('id') or
                             opt.get('sprint_id') or opt.get('test_case_id') or opt.get('comment_id') or '?')
                    name = (opt.get('team_name') or opt.get('project_name') or opt.get('summary') or opt.get('name') or
                            opt.get('sprint_name') or opt.get('comment_preview') or
                            ' '.join(str(opt[k]) for k in ('test_case_number', 'scenario') if opt.get(k)))
                    lines.append(f"- `{ident}` — {name}")
        return "\n".join(lines) if lines else json.dumps(data, indent=2)

    # Pagination envelope
    if 'items' in data and isinstance(data['items'], list):
        total = data.get('total', len(data['items']))
        offset = data.get('offset', 0)
        has_more = data.get('has_more', False)
        lines.append(f"**{len(data['items'])} of {total}** (offset {offset}{', more available' if has_more else ''})")
        lines.append("")
        shown = data['items'][:50]
        if len(data['items']) > len(shown):
            lines.append(f"_Showing the first {len(shown)} rows of this page; request JSON or a smaller max_results to see the rest._")
            lines.append("")
        lines.extend(_markdown_item_line(item) for item in shown)
        for key in MARKDOWN_EXTRA_LIST_KEYS:
            extra = data.get(key)
            if isinstance(extra, list) and extra:
                lines.append("")
                lines.append(f"**{key} ({len(extra)}):**")
                lines.extend(_markdown_item_line(item) for item in extra[:50])
        return "\n".join(lines)

    # Generic detail view: every field as nested bullets, so records inside lists (get_issue, get_test_case) show
    lines.extend(_markdown_fields({k: v for k, v in data.items() if k != 'status'}))
    return "\n".join(lines) if lines else json.dumps(data, indent=2)


def _markdown_fields(data: dict, depth: int = 0) -> list:
    """Nested markdown bullets for a dict, skipping empty values; past MARKDOWN_MAX_DEPTH a value is inline JSON."""
    pad = '  ' * depth
    lines = []
    for k, v in data.items():
        if v is None or v == '' or v == [] or v == {}:
            continue
        if isinstance(v, (dict, list)) and depth >= MARKDOWN_MAX_DEPTH:
            lines.append(f"{pad}- **{k}**: `{json.dumps(v, ensure_ascii=False)}`")
        elif isinstance(v, dict):
            lines.append(f"{pad}- **{k}**:")
            lines.extend(_markdown_fields(v, depth + 1))
        elif isinstance(v, list) and any(isinstance(item, (dict, list)) for item in v):
            lines.append(f"{pad}- **{k}** ({len(v)}):")
            for i, item in enumerate(v, 1):
                # A one-record list (the API's usual wrapper) shows its fields directly.
                record = item if isinstance(item, dict) else {'value': item}
                if len(v) == 1:
                    lines.extend(_markdown_fields(record, depth + 1))
                else:
                    lines.append(f"{pad}  - **#{i}**")
                    lines.extend(_markdown_fields(record, depth + 2))
        elif isinstance(v, list):
            lines.append(f"{pad}- **{k}**: {', '.join(str(item) for item in v)}")
        else:
            text = str(v).replace('\n', '\n' + pad + '  ')
            lines.append(f"{pad}- **{k}**: {text}")
    return lines


def _markdown_item_line(item: Any) -> str:
    """One envelope row as a markdown bullet: id, name, then a few status fields."""
    if not isinstance(item, dict):
        return f"- {item}"
    # New keys go last: test case comment rows also carry test_case_id, app build rows proj_test_data_env_id.
    ident = (item.get('issue_id') or item.get('issue_key') or
             item.get('project_id') or item.get('team_id') or
             item.get('sprint_id') or item.get('testcase_id') or
             item.get('requirement_id') or item.get('kb_id') or
             item.get('page_id') or item.get('doc_id') or
             item.get('space_key') or item.get('project_key') or
             item.get('run_id') or item.get('id') or item.get('folder_id') or
             item.get('comment_id') or item.get('test_case_id') or
             item.get('proj_test_data_file_id') or item.get('proj_test_data_env_id') or '?')
    name = (item.get('summary') or item.get('project_name') or
            item.get('team_name') or item.get('sprint_name') or
            item.get('doc_name') or item.get('page_name') or
            item.get('page_title') or item.get('space_name') or
            item.get('name') or item.get('title') or
            item.get('run_name') or item.get('folder_name') or
            item.get('environment_name') or item.get('file_name') or
            ' '.join(str(item[k]) for k in ('test_case_number', 'scenario') if item.get(k)))
    extras = [f"{fk}={item[fk]}" for fk in ('bug_status', 'status', 'severity', 'priority', 'platform', 'assignees')
              if item.get(fk)]
    line = f"- `{ident}`"
    if name:
        line += f" {name}"
    if extras:
        line += f" — {' | '.join(extras)}"
    return line


def respond(data: Any, response_format: str = "json") -> Any:
    """
    Finalize a tool response.

    - response_format='json'     → pass the dict through unchanged.
    - response_format='markdown' → wrap the rendered markdown in a dict so it
      still satisfies FastMCP's structured-content output schema.

    Tools annotate their return type as `dict`, which causes FastMCP to build
    an output_schema expecting structured content; returning a bare string
    would fail that validation ("structured_content must be a dict or None").
    Wrapping the markdown under a `markdown` key keeps the envelope structured
    while surfacing the human-readable rendering to agents.
    """
    if response_format == 'markdown':
        # Mask before rendering: the redaction middleware can't see into the rendered text
        rendered = _render_markdown(redact_secrets(data))
        status = data.get('status') if isinstance(data, dict) else 'OK'
        return {'status': status or 'OK', 'markdown': rendered}
    return data


def display_team_name(team: dict) -> Optional[str]:
    """
    Bugasura's team display-name rule: a team still on its default name is shown
    as "... Projects". Mirrors the backend's own normalisation so every tool
    renders the same name the web app does.

    Accepts rows from either /v1/teams/get ('name'/'alias') or /v1/teams/getApps
    ('team_name'/'team_alias_name').
    """
    name = team.get('name') if team.get('name') is not None else team.get('team_name')
    if name is None:
        return None
    alias = team.get('alias') or team.get('team_alias_name') or ''
    if name == alias or name == 'My Apps':
        return name.replace(' Apps', ' Projects')
    return name


def paginated(items: list, total: Optional[int] = None, offset: int = 0,
               max_results: Optional[int] = None, **extras) -> dict:
    """
    Wrap a page of items in the standard pagination envelope (mcp-builder §Pagination).

    Returns:
        {
            'status': 'OK',
            'total':       int,        # total items matching the query
            'count':       int,        # items in this response
            'offset':      int,        # echo of start_at
            'items':       list,       # the page contents
            'has_more':    bool,
            'next_offset': int | None
        }
    Extra keyword arguments are merged at the top level (e.g. 'message',
    legacy keys such as 'project_list' for backwards compatibility).
    """
    count = len(items)
    if total is None:
        # Unknown upstream total: a full page may have more behind it; total is then a lower bound
        total = count + offset
        has_more = bool(max_results) and count >= max_results
    else:
        has_more = (offset + count) < total
    next_offset = offset + count if has_more else None
    envelope = {
        'status': 'OK',
        'total': total,
        'count': count,
        'offset': offset,
        'items': items,
        'has_more': has_more,
        'next_offset': next_offset,
    }
    envelope.update(extras)
    return envelope


def paginate_upstream(upstream: dict, items_key: Optional[str] = None,
                       offset: int = 0, max_results: Optional[int] = None,
                       local: bool = False) -> dict:
    """
    Wrap a Bugasura upstream list response in the standard pagination envelope.

    items_key: name of the field carrying the list (e.g. 'project_list', 'comment_list').
               If None, the first list-valued field is used.
    local:     the endpoint returns everything; slice [offset:offset+max_results] here.
    Non-OK upstream responses pass through unchanged.
    """
    if not isinstance(upstream, dict) or upstream.get('status') != 'OK':
        return upstream
    if items_key is None:
        for k, v in upstream.items():
            if isinstance(v, list):
                items_key = k
                break
    if items_key is None:
        return upstream
    items = upstream.get(items_key)
    if not isinstance(items, list):
        return upstream
    total = (upstream.get('total_rows')
             or upstream.get('nrows')
             or upstream.get('total')
             or upstream.get('count'))
    if local:
        total = len(items)
        items = items[offset:offset + max_results] if max_results else items[offset:]
    extras = {k: v for k, v in upstream.items()
              if k not in _PAGINATION_META_KEYS
              and k != items_key
              and k != 'status'}
    return paginated(items, total=total, offset=offset, max_results=max_results, **extras)


def picker_paging(offset: int, fetched: int, total: Any, page_size: int, offset_param: str,
                  shown: Optional[int] = None) -> tuple:
    """
    Paging fields for a 'selection_required' menu, and the sentence telling the assistant how to get the next page.

    offset:       the offset this page started at (the tool's *_start_at argument).
    fetched:      rows this page read upstream; the next page starts after them.
    total:        the upstream total (e.g. total_rows), or None when unknown.
    offset_param: the tool argument that takes next_offset, e.g. 'sprint_start_at'.
    shown:        options actually listed, when some fetched rows were filtered out (default: fetched).

    Returns (fields, hint): merge fields into the menu, append hint to its instruction.
    """
    try:
        total = int(total)
    except (TypeError, ValueError):
        total = None
    has_more = fetched >= page_size if total is None else offset + fetched < total
    next_offset = offset + fetched if has_more else None
    fields = {'total': total, 'offset': offset, 'count': fetched if shown is None else shown,
              'has_more': has_more, 'next_offset': next_offset}
    hint = (f' More exist: call again with the same arguments plus {offset_param}={next_offset} for the next page.'
            if has_more else '')
    return fields, hint


def upstream_failure(response: Any, error: str) -> dict:
    """A failed reply for a non-OK upstream response; keeps api_key_required and our own failed replies as they are."""
    if isinstance(response, dict) and response.get('status') in ('failed', 'api_key_required'):
        return {k: v for k, v in response.items() if k not in ('response_body', 'response_text')}
    message = response.get('message') if isinstance(response, dict) else None
    return {
        'status': 'failed',
        'error': error,
        'error_type': 'APIError',
        'message': message or error,
    }


def picker_offset_past_end(offset_param: str, offset: int) -> dict:
    """Error for a *_start_at that is past the last row."""
    return {
        'status': 'failed',
        'error': f'Nothing at {offset_param}={offset}',
        'error_type': 'ValidationError',
        'message': f'{offset_param} is past the last item. Call again with {offset_param}=0.',
    }


def filter_large_fields(data: dict) -> dict:
    """
    Remove large unnecessary fields from API responses to reduce payload size.

    Fields removed:
    - tools_integration_settings: Large JSON containing integration configs
      (can be 100KB+, not needed by MCP clients)
    - tools_mapped_fields: Integration field mappings (also large)

    This function recursively processes nested structures (lists and dicts).
    """
    if not isinstance(data, dict):
        return data

    # Fields to remove from responses
    fields_to_remove = ['tools_integration_settings', 'tools_mapped_fields']

    # Create a new dict without the large fields
    filtered = {}
    for key, value in data.items():
        if key in fields_to_remove:
            logger.debug(f"Filtered out large field: {key}")
            continue

        # Recursively filter nested dicts
        if isinstance(value, dict):
            filtered[key] = filter_large_fields(value)
        # Recursively filter lists of dicts
        elif isinstance(value, list):
            filtered[key] = [filter_large_fields(item) if isinstance(item, dict) else item for item in value]
        else:
            filtered[key] = value

    return filtered


def redact_secrets(data):
    """Return a copy of data with credentials masked at any depth (JSON strings included): credential-named keys,
    and the value of any test data entry or variable whose name looks secret, in text fields too."""
    if isinstance(data, str) and data.lstrip().startswith(('{', '[')):
        try:
            parsed = json.loads(data)
        except ValueError:
            return data
        redacted = redact_secrets(parsed)
        # Leave a string with nothing to mask as it was, so its formatting survives
        return data if redacted == parsed else json.dumps(redacted)
    if isinstance(data, dict):
        secret_entry = any(is_secret_name(data.get(f)) for f in TEST_DATA_NAME_FIELDS)
        out = {}
        for k, v in data.items():
            if v in (None, ''):
                out[k] = v
            elif str(k).lower().replace('_', '') in SECRET_RESPONSE_KEYS or (secret_entry and k in TEST_DATA_VALUE_FIELDS):
                out[k] = REDACTED_VALUE
            elif k in TEST_DATA_TEXT_FIELDS:
                out[k] = _redact_test_data_text(v) if isinstance(v, str) else redact_test_data(v)
            else:
                out[k] = redact_secrets(v)
        return out
    if isinstance(data, list):
        return [redact_secrets(item) for item in data]
    return data


def redact_test_data(data):
    """redact_secrets for parsed test data, which may also be a plain {name: value} object: secret names mask their value."""
    if isinstance(data, dict):
        return {k: REDACTED_VALUE if is_secret_name(k) and v not in (None, '') else v
                for k, v in redact_secrets(data).items()}
    if isinstance(data, list):
        return [redact_test_data(item) for item in data]
    return redact_secrets(data)


def is_secret_name(name) -> bool:
    """True for a test data key or variable name that looks like it holds a secret (passwordLogin, db_pass, apiToken)."""
    if not isinstance(name, str) or not name.strip():
        return False
    words = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name).lower()
    if set(re.split(r'[^a-z0-9]+', words)) & SECRET_NAME_WORDS:
        return True
    squashed = re.sub(r'[^a-z0-9]', '', name.lower())
    return any(part in squashed for part in SECRET_NAME_PARTS)


# "name : value" / "name=value" markers in free text, and the sprint list's "0 : [type,key,value]" entries.
_TEXT_NAME_MARKER = re.compile(r'([A-Za-z_][\w.-]*)\s*[:=]\s*')
_BRACKET_ENTRY = re.compile(r'\[([^\[\],]*),([^\[\],]*),([^\[\]]*)\]')


def _redact_test_data_text(text: str) -> str:
    """Mask secret values in test data text: stored JSON (HTML-escaped or not) or name/value text."""
    unescaped = html.unescape(text).strip()
    if unescaped.startswith(('{', '[')):
        try:
            parsed = json.loads(unescaped)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            redacted = redact_test_data(parsed)
            return text if redacted == parsed else json.dumps(redacted)
    text = _BRACKET_ENTRY.sub(
        lambda m: f"[{m.group(1)},{m.group(2)},{REDACTED_VALUE}]" if is_secret_name(m.group(2)) else m.group(0), text)
    return ''.join(_redact_name_value_line(part) for part in re.split(r'(\||\n)', text))


def _redact_name_value_line(line: str) -> str:
    """Mask the value after each secret-looking "name:" or "name=" in one line; a value runs to the next name."""
    markers = list(_TEXT_NAME_MARKER.finditer(line))
    out, pos = [], 0
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(line)
        value = line[marker.end():end]
        core = value.rstrip(' ,;')
        if is_secret_name(marker.group(1)) and core.strip() and core.strip() != REDACTED_VALUE:
            out.append(line[pos:marker.end()] + REDACTED_VALUE + value[len(core):])
            pos = end
    out.append(line[pos:])
    return ''.join(out)


def contains_redacted(value) -> bool:
    """True when a tool argument carries a masked value back, at any depth."""
    if isinstance(value, str):
        return REDACTED_VALUE in value
    if isinstance(value, dict):
        return any(contains_redacted(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_redacted(v) for v in value)
    return False


def unescape_titles(data):
    """Return a copy of data with the HTML entities in its title and name fields (HTML_ESCAPED_TEXT_KEYS) decoded."""
    if isinstance(data, dict):
        return {k: (html.unescape(v) if k in HTML_ESCAPED_TEXT_KEYS and isinstance(v, str) else unescape_titles(v))
                for k, v in data.items()}
    if isinstance(data, list):
        return [unescape_titles(item) for item in data]
    return data


def decode_json_text(data):
    """Return a copy of data with its JSON_TEXT_KEYS fields parsed from JSON text; text that isn't JSON is kept."""
    if isinstance(data, dict):
        out = {}
        for k, v in data.items():
            if k in JSON_TEXT_KEYS and isinstance(v, str) and v.strip():
                try:
                    v = json.loads(v)
                except ValueError:
                    pass
            out[k] = decode_json_text(v) if isinstance(v, (dict, list)) and k not in JSON_TEXT_KEYS else v
        return out
    if isinstance(data, list):
        return [decode_json_text(item) for item in data]
    return data
