import { Fragment, type ReactNode, useMemo, useState } from "react";
import { plural } from "@lingui/core/macro";
import { useLingui } from "@lingui/react/macro";
import {
  type ColumnDef,
  flexRender,
  getCoreRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from "@tanstack/react-table";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
} from "lucide-react";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

interface DataGridProps<TData> {
  data: TData[];
  columns: ColumnDef<TData, unknown>[];
  isLoading?: boolean;
  emptyHeading: string;
  emptyDescription: string;
  onRowClick?: (row: TData) => void;
  selectedRowKey?: string | null;
  getRowKey?: (row: TData, index: number) => string;
  renderExpandedRow?: (row: TData) => ReactNode;
  initialSorting?: SortingState;
  pageSize?: number;
}

export function DataGrid<TData>({
  data,
  columns,
  isLoading = false,
  emptyHeading,
  emptyDescription,
  onRowClick,
  selectedRowKey,
  getRowKey,
  renderExpandedRow,
  initialSorting = [],
  pageSize = 12,
}: DataGridProps<TData>) {
  const { t } = useLingui();
  const [sorting, setSorting] = useState<SortingState>(initialSorting);
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});

  const toggleExpanded = (key: string) => {
    setExpandedKeys((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const table = useReactTable({
    data,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    initialState: {
      pagination: {
        pageSize,
      },
    },
  });

  const rows = table.getRowModel().rows;
  const pageCount = table.getPageCount();
  const currentPage = table.getState().pagination.pageIndex + 1;

  const skeletonRows = useMemo(() => Array.from({ length: 5 }, (_, i) => i), []);

  if (isLoading) {
    return (
      <div className="flex flex-col gap-2 py-2">
        {skeletonRows.map((idx) => (
          <Skeleton key={idx} className="h-9 w-full" />
        ))}
      </div>
    );
  }

  if (data.length === 0) {
    return (
      <EmptyState heading={emptyHeading} description={emptyDescription} />
    );
  }

  const headerGroups = table.getHeaderGroups();
  const headerByColId = new Map<string, string>();
  for (const hg of headerGroups) {
    for (const h of hg.headers) {
      if (typeof h.column.columnDef.header === "string") {
        headerByColId.set(h.column.id, h.column.columnDef.header);
      }
    }
  }

  return (
    <div className="flex flex-col gap-3">
      {/* Stacked cards on narrow viewports (< 640px) so every metric is readable without clipping */}
      <div className="flex flex-col gap-2.5 sm:hidden">
        {rows.map((row, index) => {
          const rowKey = getRowKey ? getRowKey(row.original, index) : row.id;
          const isSelected = Boolean(selectedRowKey && selectedRowKey === rowKey);
          const isExpanded = Boolean(renderExpandedRow && expandedKeys[rowKey]);
          const cells = row.getVisibleCells();
          const [primaryCell, ...restCells] = cells;
          const handleActivate = () => {
            if (renderExpandedRow) {
              toggleExpanded(rowKey);
            }
            if (onRowClick) {
              onRowClick(row.original);
            }
          };
          const interactive = Boolean(onRowClick || renderExpandedRow);
          return (
            <div
              key={row.id}
              onClick={interactive ? handleActivate : undefined}
              onKeyDown={
                interactive
                  ? (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        handleActivate();
                      }
                    }
                  : undefined
              }
              role={interactive ? "button" : undefined}
              tabIndex={interactive ? 0 : undefined}
              aria-expanded={renderExpandedRow ? isExpanded : undefined}
              className={cn(
                "flex flex-col gap-2.5 rounded-lg border border-border/80 bg-card p-3 transition-colors",
                interactive &&
                  "cursor-pointer hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                isSelected && "bg-accent/60 border-primary/40",
              )}
            >
              {primaryCell ? (
                <div className="flex items-start justify-between gap-2 border-b border-border/60 pb-2 text-meta">
                  <div className="min-w-0 flex-1">
                    {flexRender(
                      primaryCell.column.columnDef.cell,
                      primaryCell.getContext(),
                    )}
                  </div>
                  {renderExpandedRow ? (
                    <ChevronDown
                      className={cn(
                        "size-4 shrink-0 text-muted-foreground transition-transform",
                        isExpanded && "rotate-180 text-foreground",
                      )}
                      aria-hidden="true"
                    />
                  ) : null}
                </div>
              ) : null}
              <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-caption">
                {restCells.map((cell) => {
                  const label = headerByColId.get(cell.column.id) ?? cell.column.id;
                  return (
                    <div key={cell.id} className="flex flex-col gap-0.5 min-w-0">
                      <dt className="text-muted-foreground">{label}</dt>
                      <dd className="font-medium tabular-nums text-foreground break-words">
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </dd>
                    </div>
                  );
                })}
              </dl>
              {isExpanded && renderExpandedRow ? (
                <div
                  className="mt-1 rounded-md border border-border/70 bg-muted/40 p-2.5"
                  onClick={(e) => e.stopPropagation()}
                >
                  {renderExpandedRow(row.original)}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>

      {/* Full sortable table on sm+ viewports */}
      <div className="hidden sm:block w-full overflow-x-auto">
        <table className="w-full border-collapse text-left text-ui">
          <thead>
            {headerGroups.map((headerGroup) => (
              <tr
                key={headerGroup.id}
                className="border-b border-border text-caption font-medium text-muted-foreground"
              >
                {renderExpandedRow ? (
                  <th scope="col" className="w-8 py-2.5 pl-2 pr-1" aria-label={t`Expand`} />
                ) : null}
                {headerGroup.headers.map((header) => {
                  const canSort = header.column.getCanSort();
                  const sortDir = header.column.getIsSorted();
                  const alignRight = Boolean(
                    (header.column.columnDef.meta as { align?: string } | undefined)
                      ?.align === "right",
                  );
                  return (
                    <th
                      key={header.id}
                      scope="col"
                      className={cn(
                        "py-2.5 px-3 font-medium whitespace-nowrap select-none",
                        alignRight && "text-right",
                      )}
                    >
                      {header.isPlaceholder ? null : canSort ? (
                        <button
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className={cn(
                            "inline-flex cursor-pointer items-center gap-1 hover:text-foreground transition-colors",
                            alignRight && "flex-row-reverse",
                          )}
                        >
                          <span>
                            {flexRender(
                              header.column.columnDef.header,
                              header.getContext(),
                            )}
                          </span>
                          {sortDir === "asc" ? (
                            <ArrowUp className="size-3 shrink-0" aria-hidden="true" />
                          ) : sortDir === "desc" ? (
                            <ArrowDown className="size-3 shrink-0" aria-hidden="true" />
                          ) : (
                            <ArrowUpDown
                              className="size-3 shrink-0 opacity-45"
                              aria-hidden="true"
                            />
                          )}
                        </button>
                      ) : (
                        flexRender(
                          header.column.columnDef.header,
                          header.getContext(),
                        )
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody className="divide-y divide-border/70">
            {rows.map((row, index) => {
              const rowKey = getRowKey ? getRowKey(row.original, index) : row.id;
              const isSelected = Boolean(selectedRowKey && selectedRowKey === rowKey);
              const isExpanded = Boolean(renderExpandedRow && expandedKeys[rowKey]);
              const interactive = Boolean(onRowClick || renderExpandedRow);
              const handleActivate = () => {
                if (renderExpandedRow) {
                  toggleExpanded(rowKey);
                }
                if (onRowClick) {
                  onRowClick(row.original);
                }
              };
              const visibleCells = row.getVisibleCells();
              return (
                <Fragment key={row.id}>
                  <tr
                    onClick={interactive ? handleActivate : undefined}
                    onKeyDown={
                      interactive
                        ? (e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              handleActivate();
                            }
                          }
                        : undefined
                    }
                    tabIndex={interactive ? 0 : undefined}
                    aria-expanded={renderExpandedRow ? isExpanded : undefined}
                    className={cn(
                      "transition-colors",
                      interactive &&
                        "cursor-pointer hover:bg-hover focus-visible:outline-none focus-visible:bg-accent/50",
                      isSelected && "bg-accent/60",
                      isExpanded && "bg-muted/30",
                    )}
                  >
                    {renderExpandedRow ? (
                      <td className="w-8 py-2.5 pl-2 pr-1">
                        <ChevronDown
                          className={cn(
                            "size-3.5 text-muted-foreground transition-transform",
                            isExpanded && "rotate-180 text-foreground",
                          )}
                          aria-hidden="true"
                        />
                      </td>
                    ) : null}
                    {visibleCells.map((cell) => {
                      const alignRight = Boolean(
                        (cell.column.columnDef.meta as { align?: string } | undefined)
                          ?.align === "right",
                      );
                      return (
                        <td
                          key={cell.id}
                          className={cn(
                            "py-2.5 px-3 whitespace-nowrap",
                            alignRight && "text-right tabular-nums",
                          )}
                        >
                          {flexRender(cell.column.columnDef.cell, cell.getContext())}
                        </td>
                      );
                    })}
                  </tr>
                  {isExpanded && renderExpandedRow ? (
                    <tr className="bg-muted/25">
                      <td
                        colSpan={visibleCells.length + 1}
                        className="px-4 py-3 border-t border-border/50"
                      >
                        {renderExpandedRow(row.original)}
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>

      {pageCount > 1 ? (
        <div className="flex items-center justify-between gap-2 pt-1 text-caption text-muted-foreground">
          <span>
            {t`Page ${currentPage} of ${pageCount} (${plural(data.length, { one: "# row", other: "# rows" })})`}
          </span>
          <div className="inline-flex items-center gap-1">
            <Button
              type="button"
              variant="outline"
              size="icon-xs"
              onClick={() => table.previousPage()}
              disabled={!table.getCanPreviousPage()}
              aria-label={t`Previous page`}
              className="cursor-pointer"
            >
              <ChevronLeft className="size-3.5" aria-hidden="true" />
            </Button>
            <Button
              type="button"
              variant="outline"
              size="icon-xs"
              onClick={() => table.nextPage()}
              disabled={!table.getCanNextPage()}
              aria-label={t`Next page`}
              className="cursor-pointer"
            >
              <ChevronRight className="size-3.5" aria-hidden="true" />
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
