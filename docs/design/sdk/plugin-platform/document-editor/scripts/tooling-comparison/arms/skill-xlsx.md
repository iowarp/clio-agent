# Work with spreadsheets

Loading with `data_only=False` keeps formulas, and `keep_vba=True` keeps an
`.xlsm`'s macros. A workbook loaded with `data_only=True` and saved loses its
formulas. Input cells, formulas, merged ranges, tables, named ranges and existing
formatting are all part of the workbook. A merged cell is written through its
top-left anchor. Re-saving with a library can alter features it does not support,
such as macros, external links and unsupported objects; the original file keeps
them.

A new workbook reads well with clearly named sheets and units, appropriate number
formats, and editable inputs separated from formulas. Formulas let outputs update
with inputs. Representative results checked against independently calculated
expected values show whether the formulas do what was intended. Formatting a cell
as a percentage does not change its value: fifteen percent is stored as `0.15`.
Cross-sheet names containing spaces are quoted.

Recalculation evaluates the workbook but does not prove its formulas are correct.
An error-free result can still reference the wrong cells; representative totals
and edge cases compared with the task's intended calculation show that.

`openpyxl` writes formulas but does not evaluate them: cached results stay stale
until the workbook is opened in Excel. Here `look` calculates them for its picture.

# Edit OOXML Spreadsheets

- `openpyxl` with formulas intact (`data_only=False`) handles supported workbooks. When a save shows unrelated drift, targeted worksheet XML mutation avoids it.

- Formulas replaced with cached values stop updating. Number formats, validation, conditional formatting, protection, tables, merged ranges, names, and external-link semantics are part of the workbook.

- The real workbook is canonical.
