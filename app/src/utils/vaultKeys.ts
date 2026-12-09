/**
 * Normalizes local workspace paths into canonical S3 Vault keys (`vault/<rel>`),
 * guarding against path traversal and disambiguating non-ASCII/spaced filenames.
 */
export function buildDeliverableVaultKey(name: string, fullPath: string): string {
  const normalizedPath = String(fullPath || "").replace(/\\/g, "/");
  const marker = "/.extra/workspace/";
  const idx = normalizedPath.toLowerCase().lastIndexOf(marker);
  let rel = idx >= 0 ? normalizedPath.slice(idx + marker.length) : name;
  if (rel.toLowerCase().startsWith("vault/")) {
    rel = rel.slice("vault/".length);
  }
  const cleanSegments = rel
    .split("/")
    .filter((s) => s && s !== "." && s !== "..")
    .map((seg) => {
      const cleaned = seg.replace(/\.\./g, "_").replace(/[^A-Za-z0-9._-]/g, "_");
      if (cleaned !== seg) {
        let h = 2166136261;
        for (let i = 0; i < seg.length; i++) {
          h ^= seg.charCodeAt(i);
          h = Math.imul(h, 16777619);
        }
        const tag = (h >>> 0).toString(16).slice(0, 6);
        const dotIdx = cleaned.lastIndexOf(".");
        return dotIdx > 0
          ? `${cleaned.slice(0, dotIdx)}_${tag}${cleaned.slice(dotIdx)}`
          : `${cleaned}_${tag}`;
      }
      return cleaned;
    });
  const finalRel = cleanSegments.join("/") || `artifact_${Date.now()}`;
  return `vault/${finalRel}`.slice(0, 250);
}
