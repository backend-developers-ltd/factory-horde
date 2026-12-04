/** Joins the CSS class names that are set, skipping `false`, `null` and `undefined`. */
export function classNames(...names: (string | false | null | undefined)[]): string {
  return names.filter(Boolean).join(" ");
}
