"""Conservative rules over comparable, explicitly authored policy clauses."""
import re
from datetime import date
from decimal import Decimal

try:
    from .assistant import words
except ImportError:
    from assistant import words


CLAUSE = re.compile(r"^(?:[-*]\s+|\d+[.)]\s+)")
NUMBER = re.compile(
    r"(?:(tối đa|tối thiểu|at most|at least|<=|>=)\s*)?"
    r"(\d{1,9}(?:[.,]\d{1,2})?)\s*"
    r"(ngày làm việc|ngày lịch|ngày|business days?|calendar days?|days?|%|vnd|đồng|usd|months?|tháng|lượt|times?)", re.I,
)
UNITS = {
    **dict.fromkeys(("business day", "business days", "ngày làm việc"), "business_days"),
    **dict.fromkeys(("calendar day", "calendar days", "ngày lịch"), "calendar_days"),
    **dict.fromkeys(("day", "days", "ngày"), "days"),
    **dict.fromkeys(("month", "months", "tháng"), "months"),
    **dict.fromkeys(("lượt", "time", "times"), "count"),
    "đồng": "vnd",
}
LOWER = {"tối thiểu", "at least", ">="}
UPPER = {"tối đa", "at most", "<="}
OBLIGATIONS = {
    **dict.fromkeys(("bat buoc", "phai", "required", "mandatory", "must"), "required"),
    **dict.fromkeys(("khong bat buoc", "khong yeu cau", "khong phai", "khong can", "tu chon", "tuy chon", "optional", "not required", "need not"), "optional"),
    **dict.fromkeys(("cam", "khong duoc", "prohibited", "forbidden", "must not"), "prohibited"),
}
RELATIONS = {"requires policy": "requires", "yeu cau chinh sach": "requires",
             "excludes policy": "excludes", "loai tru chinh sach": "excludes"}


def normalized(text):
    return " ".join(words(text))


def facts(excerpt):
    line = CLAUSE.sub("", excerpt).rstrip(".").strip()
    label, separator, raw = line.partition(":")
    if not separator:
        normalized_line = normalized(line)
        for prefix in sorted(OBLIGATIONS, key=len, reverse=True):
            if normalized_line.startswith(prefix + " "):
                return ("obligation", normalized_line[len(prefix) + 1:], OBLIGATIONS[prefix])
        return None
    topic = normalized(label)
    value = raw.strip()
    if not topic or not value:
        return None
    if topic in RELATIONS and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        return ("relationship", value, RELATIONS[topic])
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return ("date", topic, date.fromisoformat(value).isoformat())
        except ValueError:
            return None
    match = NUMBER.fullmatch(value)
    if match:
        op, amount, unit = match.groups()
        op = (op or "").casefold()
        unit = unit.casefold()
        return ("numeric", topic, (Decimal(amount.replace(",", ".")), UNITS.get(unit, unit),
                                    "min" if op in LOWER else "max" if op in UPPER else "exact"))
    stance = OBLIGATIONS.get(normalized(value))
    return ("obligation", topic, stance) if stance else None


def disagreement(left, right, known_policies):
    if not left or not right or left[:2] != right[:2] or left[2] == right[2]:
        return None
    rule, topic, one = left
    two = right[2]
    if rule == "relationship" and topic not in known_policies:
        return None
    if rule == "numeric":
        amount, unit, op = one
        other_amount, other_unit, other_op = two
        if unit != other_unit:
            return None
        if op != other_op:
            if op == "min" or other_op == "max":
                if amount <= other_amount:
                    return None
            elif amount >= other_amount:
                return None
    return rule
