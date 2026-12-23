"""What the read_file tool shows of a file (D-58)."""

from warden.tools.base import ToolError
from warden.tools.specs import ReadFileArgs


def file_part(text: str, a: ReadFileArgs, limit: int) -> str:
    """What read_file shows (D-58). Before, a long file was cut at the output limit with no way to
    see the rest: 129 of the 880 lines of jira's main file. Now a part says which lines it is and
    how to read on. The text itself carries no line numbers, so it can be copied into old_text."""
    asked = a.start_line is not None or a.end_line is not None
    if not asked and len(text) <= limit:
        return text
    lines = text.splitlines()
    total = len(lines)
    first = a.start_line or 1
    last = min(a.end_line or total, total)
    if first > total:
        raise ToolError(f"{a.path} has only {total} lines")
    if last < first:
        raise ToolError("end_line must not be before start_line")
    room = limit - 200  # the header
    shown: list[str] = []
    for line in lines[first - 1 : last]:
        if len(line) + 1 > room:
            if not shown:  # one line longer than a whole result, such as minified code
                shown.append(line[:room] + " [... line cut]")
            break
        shown.append(line)
        room -= len(line) + 1
    end = first + len(shown) - 1
    more = f"; read on with start_line={end + 1}" if end < last else ""
    return f"[{a.path}: lines {first}-{end} of {total}{more}]\n" + "\n".join(shown)
