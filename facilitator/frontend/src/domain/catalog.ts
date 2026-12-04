interface CatalogEntry {
  code: string;
  label: string;
}

/** The label of a catalog entry, or its code when the catalog no longer lists it. */
export function labelFor(entries: readonly CatalogEntry[], code: string): string {
  return entries.find((entry) => entry.code === code)?.label ?? code;
}
