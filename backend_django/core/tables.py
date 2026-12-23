"""Long tables: any column sorts the whole list, and the reader picks how many rows to see.

A view describes its columns and hands over the rows; the page gets its headings, options and pager from
the shared templates:

    table = Table(request, rows, {"sender": text("Sender", by_person("name")), "size": number("Size", "size")}, "-size")
    render(request, "...", {**table.context(), ...})

    <form class="filters" data-auto>... {% include "workspace/_table_options.html" %}</form>
    <table class="t"><thead><tr>{% include "workspace/_heads.html" %}</tr></thead>...</table>
    {% include "workspace/_pager.html" %}

A table with a box in front of each row can offer to select every row, on all pages. The page asks for them
with `picks` in the address, so the view answers that first, and the template says what they are called:

    if table.wants_picks: return table.picks("email", "count")
    {% include "workspace/_select_all.html" %}

Short tables, with all their rows on the page, need none of this: app.js makes them sortable.
"""
from dataclasses import dataclass

from django.core.paginator import Paginator
from django.db.models import Case, F, Value, When
from django.db.models.functions import Lower, Replace
from django.http import JsonResponse

ROWS = {"100": 100, "200": 200, "300": 300, "400": 400, "all": 10**9}
DEFAULT_ROWS = "100"


@dataclass(frozen=True)
class Column:
    name: str
    by: tuple  # what to sort by, most important first
    down: bool  # the first click puts the largest or newest on top
    words: tuple  # the two directions, up and down


def text(name, *by):
    return Column(name, tuple(Lower(b) for b in by), False, ("A to Z", "Z to A"))


def number(name, *by):
    return Column(name, tuple(F(b) for b in by), True, ("smallest first", "largest first"))


def date(name, *by):
    return Column(name, tuple(F(b) for b in by), True, ("oldest first", "newest first"))


def by_person(field):
    """The name in '"Ann" <ann@example.com>' as people read it, without the marks around it."""
    return Replace(Replace(F(field), Value('"'), Value("")), Value("<"), Value(""))


def by_choice(field, choices):
    """The label of a choice field, which is what the page shows, not the stored value."""
    return Case(*(When(**{field: value}, then=Value(label)) for value, label in choices), default=Value(""))


def page_query(request, *drop):
    """The current filters as a query string, without the page number."""
    params = request.GET.copy()
    for name in ("page", *drop):
        params.pop(name, None)
    return params.urlencode()


class Table:
    """One page of `rows` for the order, rows and page in the address. Unknown values mean the default.

    Without `columns` the rows keep the order they come in. Rows with no value are last in both directions.
    `tie` settles equal rows, so that no row is on two pages.
    """

    def __init__(self, request, rows, columns=None, default="", tie="pk"):
        self.columns = columns or {}
        order, size = request.GET.get("order", ""), request.GET.get("rows")
        self.order = order if order.removeprefix("-") in self.columns else default
        self.rows = size if size in ROWS else DEFAULT_ROWS
        self.query = page_query(request)
        self._rest = page_query(request, "order")
        if self.columns:
            key, down = self._parts(self.order)
            rows = rows.order_by(
                *(e.desc(nulls_last=True) if down else e.asc(nulls_last=True) for e in self.columns[key].by), tie)
        self.wants_picks = "picks" in request.GET
        self._all = rows
        self.page = Paginator(rows, ROWS[self.rows]).get_page(request.GET.get("page"))

    @staticmethod
    def _parts(order):
        return order.removeprefix("-"), order.startswith("-")

    def heads(self):
        """The headings: a click sorts by that column, another click turns it around."""
        current, down = self._parts(self.order)
        for key, column in self.columns.items():
            on = key == current
            to = f"order={'-' if (not down if on else column.down) else ''}{key}"
            yield {"name": column.name, "query": f"{self._rest}&{to}" if self._rest else to,
                   "sort": ("descending" if down else "ascending") if on else ""}

    def orders(self):
        """Every order in words, for small screens, where some columns are hidden."""
        for key, column in self.columns.items():
            for sign, words in zip(("", "-") if not column.down else ("-", ""),
                                   column.words if not column.down else column.words[::-1]):
                yield {"key": sign + key, "name": f"{column.name}, {words}", "on": sign + key == self.order}

    def sizes(self):
        return [{"key": key, "name": "All rows" if key == "all" else f"{key} rows", "on": key == self.rows}
                for key in ROWS]

    def picks(self, value, emails):
        """Every row the filters let through, as [value of its box, its number of emails]."""
        response = JsonResponse({"picks": list(self._all.values_list(value, emails))})
        response["Cache-Control"] = "private, no-store"
        return response

    def context(self):
        return {"table": self, "page_obj": self.page, "query": self.query}
