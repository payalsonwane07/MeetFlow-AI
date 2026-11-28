import re
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from soupsieve import SelectorSyntaxError

_MONTHS = {
    name.casefold(): month
    for month, names in enumerate(
        (
            ("January", "Jan"),
            ("February", "Feb"),
            ("March", "Mar"),
            ("April", "Apr"),
            ("May",),
            ("June", "Jun"),
            ("July", "Jul"),
            ("August", "Aug"),
            ("September", "Sep", "Sept"),
            ("October", "Oct"),
            ("November", "Nov"),
            ("December", "Dec"),
        ),
        start=1,
    )
    for name in names
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_COLOR_NAMES = {
    "black": "#000000",
    "white": "#ffffff",
    "red": "#ff0000",
    "green": "#008000",
    "blue": "#0000ff",
    "yellow": "#ffff00",
    "gray": "#808080",
    "grey": "#808080",
    "transparent": "transparent",
}


def _header_addresses(message: Any, name: str) -> list[str]:
    return [
        address
        for _, address in getaddresses(message.get_all(name, []))
        if address
    ]


def _address(message: Any, name: str) -> str | None:
    addresses = _header_addresses(message, name)
    return addresses[0] if addresses else None


def _content_text(part: Any) -> str:
    content = part.get_content()
    if isinstance(content, bytes):
        return content.decode(part.get_content_charset() or "utf-8", errors="replace")
    return str(content)


def _declarations(style: str) -> dict[str, str]:
    result = {}
    for declaration in style.split(";"):
        name, separator, value = declaration.partition(":")
        if separator:
            result[name.strip().casefold()] = value.split("!", 1)[0].strip().casefold()
    return result


def _normalize_color(color: str | None) -> str | None:
    if not color:
        return None
    value = color.strip().casefold()
    if value in _COLOR_NAMES:
        return _COLOR_NAMES[value]
    if re.fullmatch(r"#[0-9a-f]{3}", value):
        return "#" + "".join(character * 2 for character in value[1:])
    if re.fullmatch(r"#[0-9a-f]{6}", value):
        return value

    match = re.fullmatch(
        r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})"
        r"(?:\s*,\s*([\d.]+))?\s*\)",
        value,
    )
    if match:
        channels = tuple(int(match[index]) for index in (1, 2, 3))
        if all(channel <= 255 for channel in channels):
            alpha = float(match[4]) if match[4] is not None else 1.0
            return f"rgb{channels}" if alpha > 0 else "transparent"
    return value


def _background_color(styles: dict[str, str]) -> str | None:
    background = styles.get("background-color")
    if background:
        return _normalize_color(background)
    shorthand = styles.get("background", "")
    color_match = re.search(
        r"#[0-9a-f]{3,8}\b|rgba?\([^)]*\)|\b(?:white|black|red|green|blue|yellow|gray|grey|transparent)\b",
        shorthand,
    )
    return _normalize_color(color_match.group()) if color_match else None


def _hidden_by_style(styles: dict[str, str], color: str | None, background: str | None) -> bool:
    if styles.get("display") == "none":
        return True
    if styles.get("visibility") in ("hidden", "collapse"):
        return True
    font_size = re.fullmatch(r"(-?(?:\d+(?:\.\d*)?|\.\d+))px", styles.get("font-size", ""))
    if font_size and float(font_size[1]) <= 2:
        return True
    opacity = styles.get("opacity")
    if opacity is not None:
        try:
            if float(opacity) <= 0:
                return True
        except ValueError:
            pass
    return color is not None and color == background


def _html_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    stylesheet_rules: dict[int, dict[str, str]] = {}
    for style_tag in soup.find_all("style"):
        css = style_tag.string or style_tag.get_text()
        for selector_text, declarations_text in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            styles = _declarations(declarations_text)
            for selector in selector_text.split(","):
                selector = selector.strip()
                if not selector:
                    continue
                try:
                    matches = soup.select(selector)
                except SelectorSyntaxError:
                    continue
                for element in matches:
                    stylesheet_rules.setdefault(id(element), {}).update(styles)

    visible: list[str] = []
    hidden: list[str] = []

    def walk(
        node: Tag | NavigableString,
        inherited_color: str | None = None,
        inherited_background: str | None = None,
    ) -> None:
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            value = str(node).strip()
            if value:
                visible.append(value)
            return

        if node.name in ("head", "script", "style", "noscript"):
            return

        styles = stylesheet_rules.get(id(node), {}).copy()
        styles.update(_declarations(str(node.get("style", ""))))
        color = _normalize_color(styles.get("color")) or inherited_color
        background = _background_color(styles) or inherited_background
        if _hidden_by_style(styles, color, background):
            text = node.get_text(" ", strip=True)
            if text:
                hidden.append(text)
            return

        for child in node.children:
            if isinstance(child, (Tag, NavigableString)):
                walk(child, color, background)

    root = soup.body or soup
    walk(root)
    return (
        re.sub(r"\s+", " ", " ".join(visible)).strip(),
        "\n".join(hidden),
    )


def _unescape_ics(value: str) -> str:
    return (
        value.replace(r"\n", "\n")
        .replace(r"\,", ",")
        .replace(r"\;", ";")
        .replace(r"\\", "\\")
    )


def _date_parts(value: str) -> tuple[int, int, int] | None:
    match = re.match(r"^(\d{4})(\d{2})(\d{2})", value)
    if match:
        return int(match[1]), int(match[2]), int(match[3])
    return None


def _parse_ics_datetime(value: str, tzid: str | None) -> datetime | None:
    match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?)?(Z)?", value)
    if not match:
        return None
    year, month, day = (int(match[index]) for index in (1, 2, 3))
    hour = int(match[4] or 0)
    minute = int(match[5] or 0)
    second = int(match[6] or 0)
    try:
        result = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None

    if match[7]:
        return result.replace(tzinfo=timezone.utc)
    if tzid:
        try:
            return result.replace(tzinfo=ZoneInfo(tzid))
        except (ValueError, KeyError):
            return result
    return result


def _body_dates(text: str) -> set[tuple[int | None, int, int]]:
    dates: set[tuple[int | None, int, int]] = set()
    for match in re.finditer(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", text):
        dates.add((int(match[1]), int(match[2]), int(match[3])))

    day_first = re.finditer(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_PATTERN})"
        r"(?:\s*,?\s*(\d{4}))?\b",
        text,
        re.IGNORECASE,
    )
    for match in day_first:
        dates.add(
            (
                int(match[3]) if match[3] else None,
                _MONTHS[match[2].casefold()],
                int(match[1]),
            )
        )

    month_first = re.finditer(
        rf"\b({_MONTH_PATTERN})\s+(\d{{1,2}})(?:st|nd|rd|th)?"
        r"(?:\s*,?\s*(\d{4}))?\b",
        text,
        re.IGNORECASE,
    )
    for match in month_first:
        dates.add(
            (
                int(match[3]) if match[3] else None,
                _MONTHS[match[1].casefold()],
                int(match[2]),
            )
        )
    return dates


def _calendar_events(
    calendar_text: str,
    visible_text: str,
) -> list[dict[str, Any]]:
    lines: list[str] = []
    for line in calendar_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)

    body_dates = _body_dates(visible_text)
    events: list[dict[str, Any]] = []
    current: dict[str, tuple[dict[str, str], str]] | None = None
    for line in lines:
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT" and current is not None:
            start_value = current.get("DTSTART", ({}, ""))[1]
            end_value = current.get("DTEND", ({}, ""))[1]
            start_tz = current.get("DTSTART", ({}, ""))[0].get("TZID")
            end_tz = current.get("DTEND", ({}, ""))[0].get("TZID")
            start = _parse_ics_datetime(start_value, start_tz)
            end = _parse_ics_datetime(end_value, end_tz)
            start_parts = _date_parts(start_value)

            matches_body: bool | None = None
            if start_parts and body_dates:
                year, month, day = start_parts
                matches_body = any(
                    body_month == month
                    and body_day == day
                    and (body_year is None or body_year == year)
                    for body_year, body_month, body_day in body_dates
                )

            try:
                end_after_start = start is not None and end is not None and end > start
            except TypeError:
                end_after_start = False

            events.append(
                {
                    "start": start,
                    "end": end,
                    "start_raw": start_value,
                    "end_raw": end_value,
                    "timezone": start_tz or ("UTC" if start_value.endswith("Z") else None),
                    "summary": _unescape_ics(current.get("SUMMARY", ({}, ""))[1]),
                    "valid_date": start is not None and end is not None,
                    "end_after_start": end_after_start,
                    "matches_body": matches_body,
                }
            )
            current = None
            continue
        if current is None or ":" not in line:
            continue

        left, value = line.split(":", 1)
        parts = left.split(";")
        property_name = parts[0].upper()
        parameters = {}
        for parameter in parts[1:]:
            key, separator, parameter_value = parameter.partition("=")
            if separator:
                parameters[key.upper()] = parameter_value.strip('"')
        current[property_name] = (parameters, value)
    return events


def read_eml(path: str | Path) -> dict[str, Any]:
    message = BytesParser(policy=policy.default).parsebytes(Path(path).read_bytes())
    plain_parts: list[str] = []
    html_parts: list[str] = []
    calendar_parts: list[str] = []

    for part in message.walk():
        if part.is_multipart():
            continue
        content_type = part.get_content_type().casefold()
        is_attachment = (
            part.get_content_disposition() == "attachment"
            or part.get_filename() is not None
        )
        if content_type == "text/calendar":
            calendar_parts.append(_content_text(part))
        elif not is_attachment and content_type == "text/plain":
            plain_parts.append(_content_text(part))
        elif not is_attachment and content_type == "text/html":
            html_parts.append(_content_text(part))

    html_results = [_html_text(html) for html in html_parts]
    visible_text = "\n".join(text.strip() for text in plain_parts if text.strip())
    hidden_text = "\n".join(hidden for _, hidden in html_results if hidden)
    if not visible_text and html_results:
        visible_text = "\n".join(text for text, _ in html_results if text)

    try:
        date_header = message.get("Date")
        parsed_date = parsedate_to_datetime(str(date_header)) if date_header else None
    except (TypeError, ValueError):
        parsed_date = None

    reply_to = _address(message, "Reply-To")
    recipients = ", ".join(_header_addresses(message, "To"))
    precedence = [str(value).strip().casefold() for value in message.get_all("Precedence", [])]
    is_bulk = bool(message.get_all("List-Unsubscribe")) or "bulk" in precedence

    return {
        "sender": _address(message, "From"),
        "reply_to": reply_to,
        "to": recipients,
        "subject": str(message.get("Subject", "")),
        "date": parsed_date,
        "message_id": str(message.get("Message-ID", "")),
        "is_bulk": is_bulk,
        "visible_text": visible_text,
        "hidden_text": hidden_text,
        "calendar_events": [
            event
            for calendar_text in calendar_parts
            for event in _calendar_events(calendar_text, visible_text)
        ],
    }
