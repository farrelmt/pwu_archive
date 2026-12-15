"""Fill the original Excel package while preserving its reference sheets and drawings."""
from datetime import date, datetime
from io import BytesIO
from math import ceil
from pathlib import Path
import posixpath
import re
from xml.dom import minidom
from zipfile import ZIP_DEFLATED, ZipFile

from django.core import signing

from .models import RiskRegister


TEMPLATE = Path(__file__).parent / "report_templates" / "annual_risk_template.xlsx"
MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DOWNLOAD_MARK_SALT = "risk_management.download_provenance.v1"
ANNUAL_COLUMN_WIDTHS = {
    "Identifikasi Risiko": {"C": 22, "D": 22, "E": 30, "F": 32, "H": 27, "L": 17, "M": 26},
    "Analisis & Evaluasi Risiko": {"C": 26, "D": 37, "K": 17, "M": 29},
    "Perlakuan Risiko": {"C": 26, "D": 20, "E": 38, "I": 17, "K": 23, "L": 27},
}
MONITORING_COLUMN_WIDTHS = {
    "C": 26, "D": 26, "E": 26, "F": 13, "G": 21, "K": 15, "O": 15, "S": 15, "U": 25,
}
TEMPLATE_GRID_BORDER = "1"
RISK_SEPARATOR_COLOR = "FF8AAEB7"


class Formula:
    def __init__(self, expression, value):
        self.expression = expression
        self.value = value


def _elements(node, name):
    return [child for child in node.childNodes if child.nodeType == child.ELEMENT_NODE and child.localName == name]


def _column(number):
    name = ""
    while number:
        number, digit = divmod(number - 1, 26)
        name = chr(65 + digit) + name
    return name


def _column_number(address):
    number = 0
    for char in re.match(r"[A-Z]+", address).group():
        number = number * 26 + ord(char) - 64
    return number


def _append_text(document, parent, name, text):
    node = document.createElementNS(MAIN_NS, name)
    node.appendChild(document.createTextNode(str(text)))
    parent.appendChild(node)
    return node


class AnnualTableStyles:
    """Append report styles while keeping all template style IDs valid."""

    def __init__(self, source):
        self.document = minidom.parseString(source)
        root = self.document.documentElement
        self.formats = _elements(root, "cellXfs")[0]
        self.original_formats = _elements(self.formats, "xf")
        self.styles = {}

        fill = self.document.createElementNS(MAIN_NS, "fill")
        pattern = self.node(fill, "patternFill", patternType="solid")
        self.node(pattern, "fgColor", rgb=RISK_SEPARATOR_COLOR)
        self.node(pattern, "bgColor", indexed="64")
        fill_id = self.append_style(_elements(root, "fills")[0], fill)
        self.separator = self.style_for("0", fill_id=fill_id)

    def node(self, parent, name, **attributes):
        node = self.document.createElementNS(MAIN_NS, name)
        for key, value in attributes.items():
            node.setAttribute(key, value)
        return parent.appendChild(node)

    @staticmethod
    def append_style(parent, style):
        index = int(parent.getAttribute("count"))
        parent.appendChild(style)
        parent.setAttribute("count", str(index + 1))
        return str(index)

    def style_for(self, style_id, *, fill_id="0"):
        key = (style_id, fill_id)
        if key not in self.styles:
            style = self.original_formats[int(style_id or 0)].cloneNode(True)
            style.setAttribute("borderId", TEMPLATE_GRID_BORDER)
            style.setAttribute("applyBorder", "1")
            style.setAttribute("fillId", fill_id)
            style.setAttribute("applyFill", "1")
            self.styles[key] = self.append_style(self.formats, style)
        return self.styles[key]


class TemplateReport:
    def __init__(self, *, annual_layout=False):
        with ZipFile(TEMPLATE) as source:
            self.files = {name: source.read(name) for name in source.namelist()}
        self.book = minidom.parseString(self.files["xl/workbook.xml"])
        self.rels = minidom.parseString(self.files["xl/_rels/workbook.xml.rels"])
        self.types = minidom.parseString(self.files["[Content_Types].xml"])
        targets = {node.getAttribute("Id"): node.getAttribute("Target") for node in self.rels.getElementsByTagName("Relationship")}
        self.sheets = {}
        for sheet in self.book.getElementsByTagName("sheet"):
            target = targets[sheet.getAttributeNS(REL_NS, "id")]
            self.sheets[sheet.getAttribute("name")] = target.lstrip("/") if target.startswith("/") else "xl/" + target
        self.areas = {}
        self.annual_styles = AnnualTableStyles(self.files["xl/styles.xml"]) if annual_layout else None

    def format_annual_sheet(self, document, name, start):
        sheet = document.documentElement
        quarterly = name.startswith("Pemantauan TW")
        widths = MONITORING_COLUMN_WIDTHS if quarterly else ANNUAL_COLUMN_WIDTHS[name]
        columns = _elements(sheet, "cols")[0]
        for address, width in widths.items():
            number = _column_number(address)
            for column in _elements(columns, "col"):
                first, last = (int(column.getAttribute(key)) for key in ("min", "max"))
                if number < first:
                    break
                if number <= last:
                    for left, right in ((first, number - 1), (number + 1, last)):
                        if left <= right:
                            rest = column.cloneNode(False)
                            rest.setAttribute("min", str(left))
                            rest.setAttribute("max", str(right))
                            columns.insertBefore(rest, column if left == first else column.nextSibling)
                    break
            else:
                column = None
            if column is None or number < int(column.getAttribute("min")):
                column = columns.insertBefore(document.createElementNS(MAIN_NS, "col"), column)
            column.setAttribute("min", str(number))
            column.setAttribute("max", str(number))
            column.setAttribute("width", str(width))
            column.setAttribute("customWidth", "1")

        view = document.getElementsByTagName("sheetView")[0]
        for child in [*_elements(view, "pane"), *_elements(view, "selection")]:
            view.removeChild(child)
        for attribute in ("topLeftCell", "tabSelected"):
            if view.hasAttribute(attribute):
                view.removeAttribute(attribute)
        for attribute, value in {"zoomScale": "100", "zoomScaleNormal": "100", "showGridLines": "0"}.items():
            view.setAttribute(attribute, value)
        if name == "Identifikasi Risiko":
            view.setAttribute("tabSelected", "1")
        first_scroll_column = "C" if name == "Identifikasi Risiko" else "D"
        cell = f"{first_scroll_column}{start}"
        pane = document.createElementNS(MAIN_NS, "pane")
        for attribute, value in {
            "xSplit": str(_column_number(first_scroll_column) - 1), "ySplit": str(start - 1), "topLeftCell": cell,
            "activePane": "bottomRight", "state": "frozen",
        }.items():
            pane.setAttribute(attribute, value)
        view.insertBefore(pane, view.firstChild)
        for region, address in (("topRight", f"{first_scroll_column}1"), ("bottomLeft", f"A{start}"), ("bottomRight", cell)):
            selection = document.createElementNS(MAIN_NS, "selection")
            selection.setAttribute("pane", region)
            selection.setAttribute("activeCell", address)
            selection.setAttribute("sqref", address)
            view.insertBefore(selection, pane.nextSibling)
            pane = selection

        self.format_annual_print(document, wide=quarterly)

    def format_annual_print(self, document, *, wide):
        sheet = document.documentElement
        properties = _elements(sheet, "sheetPr")
        if not properties:
            properties = [sheet.insertBefore(document.createElementNS(MAIN_NS, "sheetPr"), sheet.firstChild)]
        print_setup = document.createElementNS(MAIN_NS, "pageSetUpPr")
        print_setup.setAttribute("fitToPage", "1")
        properties[0].appendChild(print_setup)
        pages = _elements(sheet, "pageSetup")
        page = pages[0] if pages else sheet.appendChild(document.createElementNS(MAIN_NS, "pageSetup"))
        page.setAttribute("orientation", "landscape")
        page.setAttribute("paperSize", "8" if wide else "9")
        page.setAttribute("fitToWidth", "1")
        page.setAttribute("fitToHeight", "0")

    def add_risk_code_columns(self):
        for name in self.sheets:
            if name in ANNUAL_COLUMN_WIDTHS or name.startswith("Pemantauan TW"):
                self.add_risk_code_column(name)

    def add_risk_code_column(self, name):
        """Insert a styled code column after No. without changing the source template."""
        path = self.sheets[name]
        document = minidom.parseString(self.files[path])
        data = document.getElementsByTagName("sheetData")[0]

        def shifted(address):
            match = re.fullmatch(r"([A-Z]+)(\d+)", address)
            if not match:
                return address
            column, row = match.groups()
            number = _column_number(column)
            return f"{_column(number + 1) if number >= 2 and int(row) >= 7 else column}{row}"

        for row in _elements(data, "row"):
            row_number = int(row.getAttribute("r"))
            if row_number < 7:
                continue
            if row.hasAttribute("spans"):
                row.removeAttribute("spans")
            cells = _elements(row, "c")
            for cell in cells:
                cell.setAttribute("r", shifted(cell.getAttribute("r")))
            source = next((cell for cell in cells if cell.getAttribute("r") == f"C{row_number}"), None)
            if source is not None:
                inserted = document.createElementNS(MAIN_NS, "c")
                inserted.setAttribute("r", f"B{row_number}")
                if source.hasAttribute("s"):
                    inserted.setAttribute("s", source.getAttribute("s"))
                row.insertBefore(inserted, source)

        columns = document.getElementsByTagName("cols")[0]
        column_defs = _elements(columns, "col")
        for column in column_defs:
            for attribute in ("min", "max"):
                number = int(column.getAttribute(attribute))
                if number >= 2:
                    column.setAttribute(attribute, str(min(number + 1, 16384)))
        new_column = document.createElementNS(MAIN_NS, "col")
        for attribute, value in {"min": "2", "max": "2", "width": "23", "customWidth": "1"}.items():
            new_column.setAttribute(attribute, value)
        columns.insertBefore(new_column, next((col for col in column_defs if int(col.getAttribute("min")) > 2), None))

        merges = document.getElementsByTagName("mergeCells")
        if merges:
            for merge in merges[0].getElementsByTagName("mergeCell"):
                merge.setAttribute("ref", ":".join(shifted(address) for address in merge.getAttribute("ref").split(":")))
            code_merge = document.createElementNS(MAIN_NS, "mergeCell")
            code_merge.setAttribute("ref", "B7:B8")
            merges[0].appendChild(code_merge)
            merges[0].setAttribute("count", str(len(merges[0].getElementsByTagName("mergeCell"))))

        self.files[path] = document.toxml(encoding="UTF-8")
        if name.startswith("Pemantauan TW"):
            self.shift_monitoring_notes(path, shifted)

    def shift_monitoring_notes(self, path, shifted):
        relpath = "xl/worksheets/_rels/" + path.rsplit("/", 1)[-1] + ".rels"
        relationships = minidom.parseString(self.files[relpath])
        for rel in relationships.getElementsByTagName("Relationship"):
            relationship_type = rel.getAttribute("Type").rsplit("/", 1)[-1]
            if relationship_type not in {"comments", "vmlDrawing"}:
                continue
            target = posixpath.normpath(posixpath.join("xl/worksheets", rel.getAttribute("Target")))
            document = minidom.parseString(self.files[target])
            for comment in document.getElementsByTagName("comment"):
                comment.setAttribute("ref", shifted(comment.getAttribute("ref")))
            for note in document.getElementsByTagName("x:ClientData"):
                column = note.getElementsByTagName("x:Column")[0].firstChild
                column.data = str(int(column.data) + 1)
                anchor = note.getElementsByTagName("x:Anchor")[0].firstChild
                coordinates = [int(value) for value in anchor.data.split(",")]
                coordinates[0] += 1
                coordinates[4] += 1
                anchor.data = ", ".join(map(str, coordinates))
            self.files[target] = document.toxml(encoding="UTF-8")

    def mark_download(self, provenance):
        """Embed signed provenance in Excel properties, outside all visible sheets."""
        custom_ns = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
        value_ns = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
        package_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
        root_rels = minidom.parseString(self.files["_rels/.rels"])
        relationship_type = REL_NS + "/custom-properties"
        relationship = next((node for node in root_rels.getElementsByTagName("Relationship")
                             if node.getAttribute("Type") == relationship_type), None)
        path = relationship.getAttribute("Target").lstrip("/") if relationship else "docProps/custom.xml"
        if path in self.files:
            properties = minidom.parseString(self.files[path])
        else:
            properties = minidom.getDOMImplementation().createDocument(custom_ns, "Properties", None)
            properties.documentElement.setAttribute("xmlns", custom_ns)
        properties.documentElement.setAttribute("xmlns:vt", value_ns)
        values = {
            "RiskDownloadID": provenance["download_id"],
            "RiskDownloadedBy": provenance["username"],
            "RiskDownloaderName": provenance["full_name"],
            "RiskDownloadedAt": provenance["downloaded_at"],
            "RiskDownloadProvenance": signing.dumps(provenance, salt=DOWNLOAD_MARK_SALT),
        }
        for node in list(properties.getElementsByTagName("property")):
            if node.getAttribute("name") in values:
                node.parentNode.removeChild(node)
        next_pid = max([1, *[int(node.getAttribute("pid")) for node in properties.getElementsByTagName("property")]]) + 1
        for offset, (name, value) in enumerate(values.items()):
            prop = properties.createElementNS(custom_ns, "property")
            for key, text in {"fmtid": "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}", "pid": str(next_pid + offset), "name": name}.items():
                prop.setAttribute(key, text)
            text_node = properties.createElementNS(value_ns, "vt:lpwstr")
            text_node.appendChild(properties.createTextNode(value))
            prop.appendChild(text_node)
            properties.documentElement.appendChild(prop)
        if relationship is None:
            relationship = root_rels.createElementNS(package_ns, "Relationship")
            existing_ids = {node.getAttribute("Id") for node in root_rels.getElementsByTagName("Relationship")}
            rel_id = "rIdRiskDownloadProperties"
            while rel_id in existing_ids:
                rel_id += "_"
            for key, value in {"Id": rel_id, "Type": relationship_type, "Target": path}.items():
                relationship.setAttribute(key, value)
            root_rels.documentElement.appendChild(relationship)
        if not any(node.getAttribute("PartName") == "/" + path for node in self.types.getElementsByTagName("Override")):
            override = self.types.createElement("Override")
            override.setAttribute("PartName", "/" + path)
            override.setAttribute("ContentType", "application/vnd.openxmlformats-officedocument.custom-properties+xml")
            self.types.documentElement.appendChild(override)
        self.files[path] = properties.toxml(encoding="UTF-8")
        self.files["_rels/.rels"] = root_rels.toxml(encoding="UTF-8")

    def add_fourth_quarter(self):
        source_path = self.sheets["Pemantauan TW 3"]
        target_path = "xl/worksheets/sheet11.xml"
        self.files[target_path] = self.files[source_path]
        source_rels = "xl/worksheets/_rels/" + source_path.rsplit("/", 1)[-1] + ".rels"
        if source_rels in self.files:
            self.files["xl/worksheets/_rels/sheet11.xml.rels"] = self.files[source_rels]
        sheets = self.book.getElementsByTagName("sheets")[0]
        sheet = self.book.createElementNS(MAIN_NS, "sheet")
        sheet.setAttribute("name", "Pemantauan TW4")
        sheet.setAttribute("sheetId", "22")
        sheet.setAttributeNS(REL_NS, "r:id", "rIdAnnualTW4")
        sheets.insertBefore(sheet, sheets.lastChild)
        rel = self.rels.createElement("Relationship")
        for key, value in {"Id": "rIdAnnualTW4", "Type": REL_NS + "/worksheet", "Target": "worksheets/sheet11.xml"}.items():
            rel.setAttribute(key, value)
        self.rels.documentElement.appendChild(rel)
        override = self.types.createElement("Override")
        override.setAttribute("PartName", "/" + target_path)
        override.setAttribute("ContentType", "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
        self.types.documentElement.appendChild(override)
        self.sheets["Pemantauan TW4"] = target_path

    def fill(self, name, records, columns, *, metadata=None, start=10):
        path = self.sheets[name]
        document = minidom.parseString(self.files[path])
        format_annual = self.annual_styles is not None and start == 10
        if format_annual:
            self.format_annual_sheet(document, name, start)
        elif self.annual_styles:
            self.format_annual_print(document, wide=True)
        data = document.getElementsByTagName("sheetData")[0]
        rows = {int(row.getAttribute("r")): row for row in _elements(data, "row")}
        cells = {cell.getAttribute("r"): cell for row in rows.values() for cell in _elements(row, "c")}
        samples = {col: cells.get(f"{_column(col)}{start}") for col in range(1, columns + 1)}
        styles = {col: sample.getAttribute("s") if sample else "" for col, sample in samples.items()}
        if format_annual and name == "Analisis & Evaluasi Risiko":
            styles[13] = styles[3]  # Use the risk name's wrapped text style for notes.
        if format_annual and name.startswith("Pemantauan TW"):
            styles[21] = styles[7]
        if self.annual_styles:
            for row_number, row in list(rows.items()):
                if row_number >= start:
                    data.removeChild(row)
                    del rows[row_number]
                elif row_number >= start - 3:
                    for cell in _elements(row, "c"):
                        if _column_number(cell.getAttribute("r")) > columns:
                            row.removeChild(cell)
            cells = {cell.getAttribute("r"): cell for row in rows.values() for cell in _elements(row, "c")}
            merges = _elements(document.documentElement, "mergeCells")[0]
            for merge in _elements(merges, "mergeCell"):
                last_cell = merge.getAttribute("ref").rsplit(":", 1)[-1]
                if _column_number(last_cell) > columns or int(re.search(r"\d+", last_cell).group()) >= start:
                    merges.removeChild(merge)
            if not records:
                records = [[None] * columns]
        else:
            for address, cell in cells.items():
                if int(re.search(r"\d+", address).group()) >= start and _column_number(address) <= columns:
                    for child in list(cell.childNodes):
                        cell.removeChild(child)
                    if cell.hasAttribute("t"):
                        cell.removeAttribute("t")

        def cell_at(address):
            row_number = int(re.search(r"\d+", address).group())
            col = _column_number(address)
            if row_number not in rows:
                row = document.createElementNS(MAIN_NS, "row")
                row.setAttribute("r", str(row_number))
                following = None
                if not self.annual_styles or row_number < start:
                    following = next((r for number, r in sorted(rows.items()) if number > row_number), None)
                data.insertBefore(row, following)
                rows[row_number] = row
            row = rows[row_number]
            cell = cells.get(address)
            if cell is None:
                cell = document.createElementNS(MAIN_NS, "c")
                cell.setAttribute("r", address)
                following = next((c for c in _elements(row, "c") if _column_number(c.getAttribute("r")) > col), None)
                row.insertBefore(cell, following)
                cells[address] = cell
            return cell

        def write(address, value, *, body=False):
            col = _column_number(address)
            cell = cell_at(address)
            if body:
                style_id = styles.get(col)
                if name == "Analisis & Evaluasi Risiko" and col in (5, 6, 7) and value == "ü":
                    style_id = styles[6]
                if self.annual_styles:
                    style_id = self.annual_styles.style_for(style_id)
                if style_id:
                    cell.setAttribute("s", style_id)
            for child in list(cell.childNodes):
                cell.removeChild(child)
            if cell.hasAttribute("t"):
                cell.removeAttribute("t")
            if value is None or value == "":
                return
            if isinstance(value, Formula):
                _append_text(document, cell, "f", value.expression.lstrip("="))
                if isinstance(value.value, str):
                    cell.setAttribute("t", "str")
                _append_text(document, cell, "v", value.value)
            elif isinstance(value, (date, datetime)):
                day = value.date() if isinstance(value, datetime) else value
                _append_text(document, cell, "v", (day - date(1899, 12, 30)).days)
            elif isinstance(value, (int, float)):
                _append_text(document, cell, "v", value)
            else:
                text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))
                if len(text) > 32767:
                    from django.core.exceptions import ValidationError
                    raise ValidationError("Teks laporan melebihi batas Excel 32.767 karakter per sel.")
                cell.setAttribute("t", "inlineStr")
                inline = document.createElementNS(MAIN_NS, "is")
                cell.appendChild(inline)
                node = _append_text(document, inline, "t", text)
                node.setAttribute("xml:space", "preserve")

        if start == 10:
            metadata = {
                **(metadata or {}),
                "B7": "Kode Risiko",
                **{f"{_column(column)}9": f"({column})" for column in range(2, columns + 1)},
            }
        if metadata:
            for address, value in metadata.items():
                write(address, value)
                if isinstance(value, str) and "\n" in value:
                    row_number = int(re.search(r"\d+", address).group())
                    rows[row_number].setAttribute("ht", str(min(409, 15 * len(value.splitlines()))))
                    rows[row_number].setAttribute("customHeight", "1")
        widths = {}
        for node in document.getElementsByTagName("col"):
            for col in range(int(node.getAttribute("min")), min(columns, int(node.getAttribute("max"))) + 1):
                widths[col] = float(node.getAttribute("width") or 10)
        for offset, record in enumerate(records):
            row_number = start + offset
            # Empty entries separate two numbered risks without interrupting continuation rows.
            if record is None:
                for col in range(1, columns + 1):
                    cell_at(f"{_column(col)}{row_number}").setAttribute("s", self.annual_styles.separator)
                merge = document.createElementNS(MAIN_NS, "mergeCell")
                merge.setAttribute("ref", f"A{row_number}:{_column(columns)}{row_number}")
                merges.appendChild(merge)
                rows[row_number].setAttribute("ht", "9")
                rows[row_number].setAttribute("customHeight", "1")
                continue
            record = record(row_number) if callable(record) else record
            height = 26 if format_annual else 24
            for col, value in enumerate(record, 1):
                write(f"{_column(col)}{row_number}", value, body=True)
                if isinstance(value, str):
                    lines = sum(max(1, ceil(len(line) / max(5, widths.get(col, 15) - 1))) for line in value.split("\n"))
                    height = max(height, lines * 14 + 8)
            rows[row_number].setAttribute("ht", str(min(409, height)))
            rows[row_number].setAttribute("customHeight", "1")
        if self.annual_styles:
            merges.setAttribute("count", str(len(_elements(merges, "mergeCell"))))
        last = max(start, start + len(records) - 1)
        self.areas[name] = f"$A$1:${_column(columns)}${last}"
        # Remove comments about the template's sample records, preserving header notes.
        relpath = "xl/worksheets/_rels/" + path.rsplit("/", 1)[-1] + ".rels"
        if relpath in self.files:
            relationships = minidom.parseString(self.files[relpath])
            for rel in relationships.getElementsByTagName("Relationship"):
                if rel.getAttribute("Type").endswith("/comments"):
                    comments_path = posixpath.normpath(posixpath.join("xl/worksheets", rel.getAttribute("Target")))
                    if comments_path in self.files:
                        comments = minidom.parseString(self.files[comments_path])
                        for comment in list(comments.getElementsByTagName("comment")):
                            if int(re.search(r"\d+", comment.getAttribute("ref")).group()) >= start:
                                comment.parentNode.removeChild(comment)
                        self.files[comments_path] = comments.toxml(encoding="UTF-8")
        dimension = document.getElementsByTagName("dimension")
        if dimension:
            last_column = columns if self.annual_styles else max(columns, 20)
            dimension[0].setAttribute("ref", f"A1:{_column(last_column)}{max(last, max(rows))}")
        self.files[path] = document.toxml(encoding="UTF-8")

    def save(self):
        names = self.book.getElementsByTagName("definedNames")[0]
        sheets = list(self.book.getElementsByTagName("sheet"))
        for index, sheet in enumerate(sheets):
            name = sheet.getAttribute("name")
            if name not in self.areas:
                continue
            for node in list(_elements(names, "definedName")):
                if node.getAttribute("localSheetId") == str(index):
                    names.removeChild(node)
            area = self.book.createElementNS(MAIN_NS, "definedName")
            area.setAttribute("name", "_xlnm.Print_Area")
            area.setAttribute("localSheetId", str(index))
            area.appendChild(self.book.createTextNode(f"'{name}'!{self.areas[name]}"))
            names.appendChild(area)
            if self.annual_styles and name != "Pelaporan Insidental":
                titles = self.book.createElementNS(MAIN_NS, "definedName")
                titles.setAttribute("name", "_xlnm.Print_Titles")
                titles.setAttribute("localSheetId", str(index))
                titles.appendChild(self.book.createTextNode(f"'{name}'!$7:$9"))
                names.appendChild(titles)
            if self.annual_styles and name == "Identifikasi Risiko":
                for view in self.book.getElementsByTagName("workbookView"):
                    view.setAttribute("activeTab", str(index))
                    view.setAttribute("firstSheet", "0")
        for node in self.book.getElementsByTagName("calcPr"):
            node.setAttribute("fullCalcOnLoad", "1")
            node.setAttribute("forceFullCalc", "1")
        for node in list(self.rels.getElementsByTagName("Relationship")):
            if node.getAttribute("Type").endswith("/calcChain"):
                node.parentNode.removeChild(node)
        for node in list(self.types.getElementsByTagName("Override")):
            if node.getAttribute("PartName") == "/xl/calcChain.xml":
                node.parentNode.removeChild(node)
        self.files.pop("xl/calcChain.xml", None)
        self.files["xl/workbook.xml"] = self.book.toxml(encoding="UTF-8")
        self.files["xl/_rels/workbook.xml.rels"] = self.rels.toxml(encoding="UTF-8")
        self.files["[Content_Types].xml"] = self.types.toxml(encoding="UTF-8")
        if self.annual_styles:
            self.files["xl/styles.xml"] = self.annual_styles.document.toxml(encoding="UTF-8")
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as destination:
            for name, content in self.files.items():
                destination.writestr(name, content)
        output.seek(0)
        return output


def _risk_values(likelihood, impact, likelihood_column, impact_column, row):
    if likelihood is None or impact is None:
        return [likelihood, impact, None, None]
    score = likelihood * impact
    from .scoring import MATRIX_COLORS, LEVEL_BY_COLOR

    rows = [
        "CHOOSE(" + f"{likelihood_column}{row}," + ",".join(
            f'"{LEVEL_BY_COLOR[color]}"' for color in colors
        ) + ")"
        for colors in MATRIX_COLORS
    ]
    level_formula = f"CHOOSE({impact_column}{row}," + ",".join(rows) + ")"
    return [likelihood, impact, Formula(f"{likelihood_column}{row}*{impact_column}{row}", score),
            Formula(level_formula, RiskRegister.level_for(likelihood, impact))]


def annual_risk_workbook(risks, *, division, year, download_mark=None):
    report = TemplateReport(annual_layout=True)
    report.add_risk_code_columns()
    risks = list(risks)
    metadata = {
        "C4": division.name if division else "Semua Divisi",
        "C5": "\n".join(dict.fromkeys(r.risk_owner for r in risks if r.risk_owner)),
        "C6": "\n".join(dict.fromkeys(r.risk_officer for r in risks if r.risk_officer)),
    }
    identification, evaluation, treatments = [], [], []
    quarter_records = {quarter: [] for quarter in range(1, 5)}
    for number, risk in enumerate(risks, 1):
        if number > 1:
            identification.append(None)
            evaluation.append(None)
        lines = [risk.strategic_objective.splitlines(), risk.indication_items, risk.impact.splitlines()]
        cause_rows = [(
            part, risk.get_controllability_display() if risk.controllability else "",
            "", "",
        ) for part in (risk.cause.splitlines() or [""])]
        cause_rows.extend((
            cause.description, cause.get_controllability_display() if cause.controllability else "",
            cause.impact, cause.identification_notes,
        ) for cause in risk.additional_causes.all())
        for index in range(max(len(cause_rows), *(len(values) for values in lines))):
            parts = [values[index] if index < len(values) else "" for values in lines]
            cause, control, extra_impact, notes = (
                cause_rows[index] if index < len(cause_rows) else ("", "", "", "")
            )
            identification.append(lambda row, n=number, r=risk, p=parts, c=cause, control=control,
                                  extra_impact=extra_impact, notes=notes, first=index == 0: [
                n if first else None, r.risk_code if first else None, p[0], r.title if first else None,
                p[1], c, control if c else "", p[2] if first else extra_impact or p[2],
                *(_risk_values(r.inherent_likelihood, r.inherent_impact, "I", "J", row) if first
                  else [None] * 4),
                r.identification_notes if first else notes,
            ])
        control_rows = [
            (line, risk.control_effectiveness, "")
            for line in (risk.existing_controls.splitlines() or [""])
        ]
        control_rows.extend(
            (control.description, control.effectiveness, control.notes)
            for control in risk.additional_controls.all()
        )
        for index, (control, effectiveness, notes) in enumerate(control_rows):
            evaluation.append(lambda row, n=number, r=risk, c=control, e=effectiveness,
                              notes=notes, first=index == 0: [
                n if first else None, r.risk_code if first else None, r.title if first else None, c,
                *["ü" if e == value else "" for value in ("ineffective", "adequate", "effective")],
                *(_risk_values(r.residual_likelihood, r.residual_impact, "H", "I", row) if first else [None] * 4),
                "✓" if r.is_priority and first else "", r.evaluation_notes if first else notes,
            ])
        for index, treatment in enumerate(risk.treatments.all()):
            if index == 0 and treatments:
                treatments.append(None)
            treatments.append(lambda row, n=number, r=risk, t=treatment, first=index == 0: [
                n if first else None, r.risk_code if first else None, r.title if first else None, t.option, t.action_plan,
                *(_risk_values(r.expected_treatment.expected_likelihood, r.expected_treatment.expected_impact, "F", "G", row)
                  if first else [None] * 4),
                t.target_date, t.responsible_person, t.notes,
            ])
        for monitoring in risk.monitorings.all():
            if monitoring.year != year:
                continue
            rows = quarter_records[monitoring.quarter]
            if rows:
                rows.append(None)
            actions = sorted(
                monitoring.actions_with_plans,
                key=lambda action: (action.treatment_id is None, action.treatment_id or 0, action.pk),
            ) or [None]
            for index, action in enumerate(actions):
                def monitoring_row(row, m=monitoring, a=action, first=index == 0, n=number, r=risk):
                    values = [n if first else None, r.risk_code if first else None, r.title if first else None,
                              a.plan_description if a else None, a.realization if a else None,
                              a.target_date if a else None, a.responsible_person if a else None]
                    if first:
                        values += _risk_values(r.residual_likelihood, r.residual_impact, "H", "I", row)
                        values += _risk_values(m.final_likelihood, m.final_impact, "L", "M", row)
                    else:
                        values += [None] * 8
                    expected = r.expected_treatment
                    values += _risk_values(expected.expected_likelihood, expected.expected_impact, "P", "Q", row) if first and expected else [None] * 4
                    deviation = expected.expected_score - m.final_score if first and expected and expected.expected_score is not None else None
                    values += [Formula(f"R{row}-N{row}", deviation) if deviation is not None else None,
                               "\n".join(filter(None, [m.evaluation_notes, m.business_environment_changes])) if first else None]
                    return values
                rows.append(monitoring_row)
    report.fill("Identifikasi Risiko", identification, 13,
                metadata={**metadata, "C2": f"Identifikasi Risiko — {year}"})
    report.fill("Analisis & Evaluasi Risiko", evaluation, 13,
                metadata={**metadata, "C2": f"Analisis dan Evaluasi Risiko — {year}"})
    report.fill("Perlakuan Risiko", treatments, 12,
                metadata={**metadata, "D2": f"Perlakuan Risiko — {year}"})
    quarter_sheets = {1: "Pemantauan TW1", 2: "Pemantauan TW2", 3: "Pemantauan TW 3"}
    if quarter_records[4]:
        report.add_fourth_quarter()
        quarter_sheets[4] = "Pemantauan TW4"
    for quarter, name in quarter_sheets.items():
        report.fill(name, quarter_records[quarter], 21,
                    metadata={**metadata, "C2": f"Pemantauan Risiko Triwulan {quarter} — {year}"})
    # This system has no incidental-report records; return the original blank form.
    report.fill("Pelaporan Insidental", [], 17, start=7)
    if download_mark is not None:
        report.mark_download(download_mark)
    return report.save()


def empty_import_workbook():
    """Return the official workbook layout without any example risk data."""
    report = TemplateReport()
    report.add_risk_code_columns()
    report.add_fourth_quarter()
    names = (
        ("Identifikasi Risiko", 13),
        ("Analisis & Evaluasi Risiko", 13),
        ("Perlakuan Risiko", 12),
        ("Pemantauan TW1", 21),
        ("Pemantauan TW2", 21),
        ("Pemantauan TW 3", 21),
        ("Pemantauan TW4", 21),
    )
    for name, columns in names:
        report.fill(name, [], columns, metadata={
            "C4": "", "C5": "", "C6": "",
        })
    report.fill("Pelaporan Insidental", [], 17, start=7,
                metadata={"C4": "", "C5": "", "C6": ""})
    return report.save()
