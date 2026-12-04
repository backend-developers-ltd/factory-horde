const LARGER_UNITS = ["MB", "GB"] as const;
const STEP = 1000;

/** Formats a size in decimal units, as file managers show it: 2_400_000 bytes becomes `2.4 MB`. */
export function formatFileSize(bytes: number): string {
  if (bytes < STEP) {
    return `${bytes} bytes`;
  }
  let value = bytes / STEP;
  let unit = "KB";
  for (const larger of LARGER_UNITS) {
    if (value < STEP) {
      break;
    }
    value /= STEP;
    unit = larger;
  }
  const rounded = value < 10 ? value.toFixed(1) : Math.round(value).toString();
  return `${rounded} ${unit}`;
}
