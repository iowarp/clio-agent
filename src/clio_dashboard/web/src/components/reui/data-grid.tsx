import { useMemo, useState } from "react";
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
  initialSorting = [],
  pageSize = 12,
}: DataGridProps<TData>) {
  const { t } = useLingui();
  const [sorting, setSorting] = useState<SortingState>(initialSorting);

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

  return (
    <div className="flex flex-col gap-3">
      <div className="w-full overflow-x-auto">
        <table className="w-full border-collapse text-left text-ui">
          <thead>
            {table.getHeaderGroups().map((headerGroup) => (
              <tr
                key={headerGroup.id}
                className="border-b border-border text-caption font-medium text-muted-foreground"
              >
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
              return (
                <tr
                  key={row.id}
                  onClick={onRowClick ? () => onRowClick(row.original) : undefined}
                  onKeyDown={
                    onRowClick
                      ? (e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            onRowClick(row.original);
                          }
                        }
                      : undefined
                  }
                  tabIndex={onRowClick ? 0 : undefined}
                  className={cn(
                    "transition-colors",
                    onRowClick &&
                      "cursor-pointer hover:bg-hover focus-visible:outline-none focus-visible:bg-accent/50",
                    isSelected && "bg-accent/60",
                  )}
                >
                  {row.getVisibleCells().map((cell) => {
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
              );
            })}
          </tbody>
        </table>
      </div>

      {pageCount > 1 ? (
        <div className="flex items-center justify-between gap-2 pt-1 text-caption text-muted-foreground">
          <span>
            {t`Page ${currentPage} of ${pageCount} (${data.length} rows)`}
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
