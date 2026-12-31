from openpyxl.cell import Cell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def sheet(book, title, headers, widths):
    page = book.create_sheet(title)
    page.freeze_panes = "A2"
    page.append(headers)
    page.row_dimensions[1].height = 25
    for i, width in enumerate(widths, 1):
        page.column_dimensions[get_column_letter(i)].width = width
        cell = page.cell(1, i)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="185C59")
        cell.alignment = Alignment(vertical="center", horizontal="center")
    return page


def append(page, values):
    # Значения из справочника могут начинаться со знака равенства.
    cells = [Cell(page, value=value) for value in values]
    for cell in cells:
        if cell.data_type == "f":
            cell.data_type = "s"
    page.append(cells)
