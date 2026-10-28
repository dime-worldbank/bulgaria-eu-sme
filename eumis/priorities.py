"""Match project IDs to the portal's axis-filtered project lists."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from .source import Client, DataError, xml_root
from .legal_status import parse_statuses

LOG = logging.getLogger("eumis")
BASE = "https://2020.eufunds.bg"
PROGRAMME_ID = 8010785
PROGRAMME_NAME = 'Programme "Competitiveness and Innovation in Enterprises" 2021-2027'
# Recognise project identifiers belonging to the selected programme.
PROJECT_ID = re.compile(r"BG16RFPR001-\d+\.\d+-\d+(?:-C\d+)?")


@dataclass
# Represent one part of the webpage, with its text and nested elements.
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)

    # Collect the text inside this part of the page.
    def text(self):
        return " ".join(child if isinstance(child, str) else child.text() for child in self.children).strip()

    # Find matching page elements, including those inside other elements.
    def find_all(self, tag):
        for child in self.children:
            if isinstance(child, Node):
                if child.tag == tag:
                    yield child
                yield from child.find_all(tag)


# Read webpage tables and links without needing an extra Python package.
class Page(HTMLParser):
    # Start with an empty page and fill it from the downloaded HTML.
    def __init__(self, body: bytes):
        super().__init__(convert_charrefs=True)
        self.root = Node("document")
        self.stack = [self.root]
        self.feed(body.decode("utf-8-sig"))

    # Add each opening HTML element under its current parent.
    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(node)

    # Move back to the parent when an HTML element ends.
    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    # Keep the text found between HTML tags.
    def handle_data(self, data):
        self.stack[-1].children.append(data)


# Find the official axis names and the filters used to list their projects.
def discover_axes(body: bytes) -> list[dict]:
    page = Page(body)
    if PROGRAMME_NAME not in page.root.text():
        raise DataError("Priority page does not identify the expected programme")
    axes = {}
    previous = None
    for row in page.root.find_all("tr"):
        section = row.attrs.get("data-section")
        if section and "level3" not in row.attrs.get("class", ""):
            # The axis name is in the preceding row; its project filter is in a link.
            cells = list(previous.find_all("td")) if previous else []
            links = list(row.find_all("a"))
            if not cells:
                raise DataError("Priority page structure changed: missing axis label")
            if not links and row.text().strip() == "There are no procedures by this Priority Axis":
                axes[section] = {"id": section, "name": cells[0].text(), "token": None}
                previous = row
                continue
            if not links:
                raise DataError("Priority page structure changed: missing axis link")
            href = links[0].attrs.get("href", "")
            query = parse_qs(urlsplit(href).query)
            token = query.get("Prior", query.get("prior", []))
            if len(token) != 1:
                raise DataError("Priority page structure changed: missing axis filter")
            axes[section] = {"id": section, "name": cells[0].text(), "token": token[0]}
        previous = row
    if not axes:
        raise DataError("No priority axes found; refusing an empty mapping")
    return list(axes.values())


# Find the full XML export and the expected project count for one axis.
def export_link(body: bytes, token: str) -> tuple[str, int]:
    page = Page(body)
    count = None
    for row in page.root.find_all("tr"):
        cells = list(row.find_all("td"))
        if len(cells) == 2 and cells[0].text() == "Total count of contracts":
            count = int(re.sub(r"\s", "", cells[1].text()))
    for link in page.root.find_all("a"):
        url = urljoin(BASE, link.attrs.get("href", ""))
        parts = urlsplit(url)
        query = {k.lower(): v for k, v in parse_qs(parts.query).items()}
        # Only accept an official export link that keeps the requested axis filter.
        if (parts.netloc == "2020.eufunds.bg" and parts.path == f"/en/{PROGRAMME_ID}/0/Project/ExportToXml"
                and query.get("prior") == [token]):
            if count is None:
                raise DataError("Project-search response has no total count")
            return url, count
    raise DataError("Could not find the XML export retaining the priority filter")


# Read which project IDs belong to the requested axis.
def parse_membership(body: bytes, axis_name: str) -> set[str]:
    root = xml_root(body)
    tables = root.findall("./Tables/Table")
    if len(tables) < 2:
        raise DataError("Expected a project-search XML report")
    rows = lambda table: [[cell.findtext("Value", "") for cell in row.findall("./Cells/Cell")]
                          for row in table.findall("./Rows/Row")]
    # Check the report heading before accepting its project list.
    filters = {row[0]: row[1] for row in rows(tables[0]) if len(row) == 2}
    if filters.get("Programme") != PROGRAMME_NAME or filters.get("Priority Axis") != axis_name:
        raise DataError("Project export does not match the requested programme and priority axis")
    table = rows(tables[1])
    if not table or "Project proposal number" not in table[0]:
        raise DataError("Project export is missing its identifier column")
    # Use the identifier column, not project IDs mentioned in descriptions.
    index = table[0].index("Project proposal number")
    ids = set()
    for row in table[1:]:
        if len(row) != len(table[0]):
            raise DataError("Project export contains a malformed row")
        value = row[index].strip()
        if not PROJECT_ID.fullmatch(value):
            raise DataError(f"Unexpected project identifier in priority export: {value!r}")
        # Remove a contract-version suffix so the ID matches the API project ID.
        ids.add(re.sub(r"-C\d+$", "", value))
    return ids


# Build the project-to-axis lookup from the official portal exports.
def fetch_priorities(client: Client) -> dict:
    source = f"{BASE}/en/{PROGRAMME_ID}/0/PriorityLines"
    axes = discover_axes(client.get(source, "priority-lines.html", "text/html"))
    projects = {}
    statuses = {}
    for axis in axes:
        if axis["token"] is None:
            axis.update({"source_url": source, "project_count": 0})
            LOG.info("AXIS name=%s projects=0; portal confirms no procedures", axis["name"])
            continue
        search = f"{BASE}/en/{PROGRAMME_ID}/0/Project/Search?" + urlencode({"Prior": axis["token"], "showRes": "True"})
        page = client.get(search, f"axis-{axis['id']}-search.html", "text/html", referer=source)
        url, expected = export_link(page, axis["token"])
        body = client.get(url, f"axis-{axis['id']}.xml", "application/xml", referer=search)
        ids = parse_membership(body, axis["name"])
        for key, value in parse_statuses(body).items():
            if key in statuses and statuses[key] != value:
                raise DataError(f'Conflicting legal status across priority exports for {key}')
            statuses[key] = value
        if len(ids) != expected:
            raise DataError(f"Axis {axis['name']}: export has {len(ids)} projects, search reports {expected}")
        LOG.info("AXIS name=%s projects=%s", axis["name"], len(ids))
        axis.update({"source_url": url, "project_count": len(ids)})
        # Keep every confirmed axis because a project can belong to more than one.
        for project_id in ids:
            projects.setdefault(project_id, []).append(axis["name"])
    return {"programme_id": PROGRAMME_ID, "source_url": source, "axes": axes, "projects": projects, "beneficiary_legal_status": statuses}


# Check the programme and lookup format before using the axis mapping.
def validate_mapping(mapping: dict) -> dict[str, list[str]]:
    if not isinstance(mapping, dict) or mapping.get("programme_id") != PROGRAMME_ID:
        raise DataError("Priority mapping belongs to a different programme")
    projects = mapping.get("projects")
    if not isinstance(projects, dict):
        raise DataError("Priority mapping has no project lookup")
    for key, names in projects.items():
        if not PROJECT_ID.fullmatch(key) or not isinstance(names, list) or not names or any(not isinstance(x, str) or not x.strip() for x in names):
            raise DataError(f"Invalid priority mapping for {key!r}")
    return projects
