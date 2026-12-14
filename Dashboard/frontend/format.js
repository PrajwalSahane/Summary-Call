export const escape = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
export const n = (value, digits = 0) =>
  value == null
    ? "Not recorded"
    : new Intl.NumberFormat("en-IN", { maximumFractionDigits: digits }).format(
        Number(value),
      );
export const short = (value) =>
  value == null
    ? "—"
    : new Intl.NumberFormat("en", {
        notation: "compact",
        maximumFractionDigits: 1,
      }).format(Number(value));
export const usd = (value) =>
  value == null
    ? "Not recorded"
    : "$" + Number(value).toFixed(Number(value) < 1 ? 4 : 2);
export const seconds = (value) =>
  value == null ? "Not recorded" : n(value, 1) + " s";
export const title = (value) =>
  String(value || "unknown")
    .replaceAll("_", " ")
    .replace(/^./, (s) => s.toUpperCase());
export function query(filters) {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(filters)) if (v) params.set(k, v);
  return params.toString();
}
